"""AI 分析报告：取一期数据并生成报告快照（一期计划“数据约定 B”，二期计划“数据约定 D”加地块；不含 ai 键）。

探头读数只通过 095 的任务函数取（ai_report_context / ai_report_channel_rows / ai_report_weather_rows）；
塘的面积品种、预警、养殖记录、照片是在 farm.company() 下直接查表，范围限定为 context 给出的塘口，
照质量报告的读法，但只取快照里列出的字段：不取处理人、备注等。
授权没开的种类，对应的键整个不出现，也不留任何痕迹（完整率行、设备说明、回顾、标准、缺数说明）。

地块（二期）：context 的 units 每项带 unit_type（没有时当塘口）和地块档案
（作物编码、作物名、土壤质地、田间持水量）。
地块的土壤四项（41301–41304）经同一个读数函数取，合格判断同水质；探头换算的氮磷钾（41307–41309）不取。
作物低温只认作物编码（荔枝、龙眼寒害临界温度，圣女果霜冻三档），记进 weather.hazards；干旱、pH 只“参照”。

氮磷钾（三期，土壤氮磷钾计划“数据约定 C”）：开了“报告和检测资料”时，soil.units[] 每项多 nutrients
（来自化验单或直接填写的化验值，经 soil_nutrient_reads.latest 在公司任务身份下读，不带保险侧范围条件），
soil 多 undated_lab_count（没填采样日期、未列入本期的化验样本份数）。

地块预警、天气预警和种植记录（四期，“数据约定 D”）：开了“预警”时，预警按单元取（塘口水质、地块土壤、
设备离线），再加上本基地的天气预警（不挂单元，unit 写“全基地”，说明去掉标准号）；每条多 key（单元键，
天气预警为 null）和 type（标题：水质预警 / 土壤预警 / 暴雨预警… / 设备离线），供候选句按地块、按灾害分句；
一览表里地块的本期预警数照实写。开了“养殖记录”且基地有地块时多 planting（种植记录：各类次数、
最多 30 条明细（新的在前）、多出的条数），不含作废的，单元写键（f1…），不写名称。
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

from huahai_iot.metrics import METRIC_REGISTRY

from . import ai_report_standards as std
from . import planting_records, quality_reports, soil_nutrient_reads
from .ai_report_rain import GAP_SECONDS, DayRain, RainCounter, rain_grade, weather_bounds, weather_day
from .ai_report_stats import (
    LOCAL,
    DoCheck,
    Series,
    accept_water,
    accept_weather,
    completeness,
    crop_cold,
    drought_grade,
    natural_day,
    soil_ph_band,
    wind_grade,
    wind_grade_text,
    wind_rose,
)
from .alert_view import type_label
from .models import measure_labels
from .quality_report_analysis import instant, number, partition_alerts
from .quality_report_facts import PeriodPeaks, _stream

SCHEMA = "ai-report-facts-v3"
CHUNK = timedelta(days=31)
WATER_CODES = {std.METRICS["do"]: "do", std.METRICS["water_temp"]: "temp", std.METRICS["ph"]: "ph"}
# 地块土壤四项：指标编号 → 快照里的名字（探头换算的氮磷钾 41307–41309 不在其中，读到也丢掉）
SOIL_CODES = {
    std.METRICS["soil_temp"]: "temp",
    std.METRICS["soil_humidity"]: "humidity",
    std.METRICS["soil_ec"]: "ec",
    std.METRICS["soil_ph"]: "ph",
}
# 各项的显示位数（电导率 mS/cm 两位，其余一位）
SOIL_PLACES = {"temp": 1, "humidity": 1, "ec": 2, "ph": 1}
# 天气预警不挂单元：“单元”一格写全基地
WHOLE_BASE = "全基地"
# 预警说明括号里的标准号（GB/T 28592-2012、QX/T 88-2008、HJ 964-2018、GB 11607-89 这类）
_STANDARD_CODE = re.compile(r"[A-Z]{2,3}(?:/[A-Z])? ?\d+(?:\.\d+)?-\d{2,4}")
_BRACKET = re.compile(r"（([^（）]*)）")
# 种植记录：明细最多列几条（新的在前），多出的只计数
MAX_PLANTING = 30
WEATHER_CODES = {
    std.METRICS["air_temp"]: "temp",
    std.METRICS["humidity"]: "humidity",
    std.METRICS["wind_speed"]: "wind",
    std.METRICS["wind_dir"]: "dir",
    std.METRICS["rain"]: "rain",
}
# 日雨量达到这些等级算灾害性天气（大雨及以上）
HAZARD_RAIN = {"大雨", "暴雨", "大暴雨", "特大暴雨"}
SEVERITY = {"WARNING": "预警", "CRITICAL": "严重"}
EVENT_WORDS = {"STOCK": "放苗", "SUPPLEMENT": "补苗", "HARVEST": "捕捞"}
MAX_PHOTOS = 6
LOW_RATE = Decimal("95")
MISSING_DAYS_SHOWN = 5
WEATHER_LABEL = "气象站"
NO_STATION = "本基地无气象站"


# ---------- 小工具 ----------


def _fmt(value: Decimal | None, places: int = 1) -> str | None:
    """按显示位数四舍五入成字符串；没有数据返回 None。"""
    if value is None:
        return None
    return str(value.quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP))


def _plain(value) -> str | None:
    """去掉多余的 0（投喂公斤、预警值）。"""
    value = number(value) if value is not None else None
    if value is None:
        return None
    return format(value.normalize() if value != 0 else Decimal(0), "f")


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def _at(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, UTC)


def _md(day: date) -> str:
    return day.strftime("%m-%d")


def _clock(value) -> str | None:
    return instant(value).astimezone(LOCAL).strftime("%Y-%m-%d %H:%M") if value else None


def _days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def _alias(index: int, word: str = "塘口") -> str:
    """塘口A、塘口B……塘口Z、塘口AA……；地块同样写成地块A、地块B……"""
    letters = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return word + letters


def _day_list(days: list[date]) -> str:
    shown = "、".join(_md(d) for d in days[:MISSING_DAYS_SHOWN])
    return shown + (f" 等 {len(days)} 天" if len(days) > MISSING_DAYS_SHOWN else "")


def _coverage(hours: set[datetime], start: date, end: date, since: date | None) -> tuple[int, int]:
    """与 ai_report_stats.completeness 同一口径的（有数据小时数, 应有小时数），供合并整体完整率。"""
    per_day: dict[date, int] = defaultdict(int)
    for at in hours:
        per_day[natural_day(at)] += 1
    have = total = 0
    for day in _days(start, end):
        if since is None or day < since:
            continue
        have += min(per_day.get(day, 0), 24)
        total += 24
    return have, total


def _percent(have: int, total: int) -> str | None:
    if not total:
        return None
    return _fmt(Decimal(have) * 100 / total)


def _chunks(left: datetime, right: datetime):
    while left < right:
        until = min(left + CHUNK, right)
        yield left, until
        left = until


def _code(row: dict) -> int | None:
    frozen = row.get("frozen") or {}
    channel = row.get("channel") or {}
    raw = frozen.get("metric_code", channel.get("metric_code"))
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


# ---------- 预警、养殖记录、照片 ----------


def _alerts(tx, unit_ids: list[str], station_id: str, left: datetime, right: datetime) -> list[dict]:
    """期间预警：照 quality_report_facts.period_alerts，但不读处理人和备注。

    四期：单元的预警（塘口水质、地块土壤、设备离线）之外，加上本基地的天气预警（kind='WEATHER'，不挂单元）。
    """
    rows = tx.all(
        """SELECT a.alert_id AS event_id,a.unit_id,a.kind,a.hazard,a.metric_code,a.severity,a.condition,
 a.opened_at AS triggered_at,a.recovered_at,c.closed_at,a.peak_value,a.last_value,a.threshold_text,
 a.handled_at,h.measures
 FROM farm.alerts a
 LEFT JOIN LATERAL (SELECT max(l.at) AS closed_at FROM farm.alert_logs l
   WHERE l.organization_id=a.organization_id AND l.alert_id=a.alert_id
   AND l.kind IN ('CLOSED','RULE_CHANGED')) c ON a.condition='CLOSED'
 LEFT JOIN LATERAL (SELECT l2.measures FROM farm.alert_logs l2
   WHERE l2.organization_id=a.organization_id AND l2.alert_id=a.alert_id AND l2.kind='HANDLED'
   ORDER BY l2.at DESC,l2.log_id DESC LIMIT 1) h ON true
 WHERE a.organization_id=%s
 AND (a.unit_id=ANY(%s::uuid[]) OR (a.kind='WEATHER' AND a.station_id=%s::uuid))
 AND a.opened_at<%s
 AND (a.condition='ACTIVE' OR coalesce(a.recovered_at,c.closed_at,a.opened_at)>=%s)
 ORDER BY a.opened_at,a.alert_id""",
        (tx.org, unit_ids, station_id, right, left),
    )
    result = []
    for row in rows:
        ended = row.get("recovered_at") or row.get("closed_at")
        if not (instant(row["triggered_at"]) < right and (ended is None or instant(ended) >= left)):
            continue
        result.append(
            {
                **row,
                "unit_id": None if row.get("unit_id") is None else str(row["unit_id"]),
                "recovered_at": ended,
                "source_type": "ALERT_ENGINE",
                "test_only": False,
            }
        )
    kept, _ = partition_alerts(result)
    return kept


def _weather_text(threshold: str, name: str = "") -> str:
    """天气预警说明去掉括号里的标准号：“近 24 小时雨量 ≥ 50 mm（暴雨，参照 GB/T 28592-2012）”
    → “近 24 小时雨量 ≥ 50 mm（暴雨）”；括号里只剩标准号时整个括号去掉。
    name 给出时（灾害短名，前面会写成“暴雨：…”），括号里和它相同的那一段也去掉，免得重复。"""

    def keep(match):
        parts = [p for p in match.group(1).split("，") if not _STANDARD_CODE.search(p) and p != name]
        return "（" + "，".join(parts) + "）" if parts else ""

    return _BRACKET.sub(keep, threshold).strip()


def _alert_text(row: dict, metrics: dict) -> str:
    if row.get("kind") == "DEVICE":
        return "设备离线"
    if row.get("kind") == "WEATHER":
        # 天气预警：“灾害短名：说明”（如“暴雨：近 24 小时雨量 ≥ 50 mm”
        # “大风：瞬时风速 ≥ 24.5 m/s（参照 10 级）”），
        # 不按水质的“偏低 / 偏高”拼；没有说明时只写短名
        name = type_label("WEATHER", None, row.get("hazard")).removesuffix("预警")
        text = _weather_text(row.get("threshold_text") or "", name)
        return f"{name}：{text}" if text else name
    meta = metrics.get(row.get("metric_code"), {})
    name = meta.get("name") or str(row.get("metric_code"))
    words = row.get("threshold_text") or ""
    low, high = "低于" in words, "高于" in words
    level = "过" if row.get("severity") == "CRITICAL" else "偏"
    direction = level + ("低" if low else "高") if low != high else "异常"
    head = name + (" " if name[-1:].isascii() and name[-1:].isalpha() else "") + direction
    value = _plain(row.get("peak_value") if row.get("peak_value") is not None else row.get("last_value"))
    if value is None:
        return head
    unit = meta.get("unit")
    return head + " " + value + (" " + unit if unit and unit not in {"—", "-"} else "")


def _records(tx, unit_ids: list[str], left: datetime, right: datetime) -> list[dict]:
    """养殖记录：照 quality_report_facts 的作业查询，只取类型、时间、塘、方向、数量和投喂公斤。

    投喂量口径同 insurer_records._events：整条记录的投喂公斤记在主塘期（primary_cycle_id）所在的塘。
    """
    return tx.all(
        """SELECT r.revision_id,r.occurred_at,e.event_type,
        coalesce((SELECT jsonb_agg(jsonb_build_object('unit_id',l.unit_id,'direction',l.direction,
          'count_value',l.count_value::text))
        FROM farm.production_record_locations l
        WHERE l.revision_id=r.revision_id AND l.unit_id=ANY(%s::uuid[])),'[]') AS lines,
        (SELECT fc.unit_id FROM farm.unit_cycles fc WHERE fc.organization_id=r.organization_id
        AND fc.cycle_id=e.primary_cycle_id) AS primary_unit_id,
        (coalesce((SELECT sum(m.quantity_kg) FROM farm.material_uses m
        WHERE m.feeding_event_revision_id=r.revision_id),0)
        + coalesce((SELECT sum(f.quantity_kg) FROM farm.feed_record_lines f
        WHERE f.revision_id=r.revision_id),0))::text AS feed_kg
        FROM farm.production_events e JOIN farm.record_revisions r USING(revision_id)
        JOIN farm.business_records b ON b.current_revision_id=r.revision_id
        WHERE r.organization_id=%s AND r.operation<>'VOID' AND r.occurred_at>=%s AND r.occurred_at<%s
        AND EXISTS(SELECT 1 FROM farm.production_record_locations l
        WHERE l.revision_id=r.revision_id AND l.unit_id=ANY(%s::uuid[])) ORDER BY
        r.occurred_at,r.revision_id""",
        (unit_ids, tx.org, left, right, unit_ids),
    )


def _records_block(
    rows: list[dict], keys: dict[str, str], names: dict[str, str], missing: list[str]
) -> dict | None:
    if not rows:
        return None
    per: dict[str, dict] = {}
    unknown_feed: set[str] = set()  # 有投喂记录但找不到主塘的塘：投喂量和天数写 null
    for row in rows:
        day = natural_day(instant(row["occurred_at"]))
        event = row.get("event_type")
        lines = [line for line in row.get("lines") or [] if str(line["unit_id"]) in keys]
        if event == "FEED":
            primary = row.get("primary_unit_id")
            primary = str(primary) if primary is not None else None
            if primary is None:
                for line in lines:
                    unit = str(line["unit_id"])
                    per.setdefault(unit, _empty_record())
                    unknown_feed.add(unit)
            elif primary in keys:
                item = per.setdefault(primary, _empty_record())
                item["feed"] += number(row.get("feed_kg")) or Decimal(0)
                item["feed_days"].add(day)
            # 主塘不在本报告范围：这条投喂量属于别的塘，不计
            continue
        for line in lines:
            direction = line.get("direction")
            # 观察行不是数量变化（同 insurer_records 的 direction<>'OBSERVATION'）
            if direction not in {"IN", "OUT"}:
                continue
            unit = str(line["unit_id"])
            item = per.setdefault(unit, _empty_record())
            if event == "MORTALITY":
                if direction != "OUT":
                    continue
                count = number(line.get("count_value"))
                item["dead"] = None if count is None or item["dead"] is None else item["dead"] + count
            elif event == "TRANSFER":
                item["events"].append((day, "转入" if direction == "IN" else "转出"))
            elif event in EVENT_WORDS:
                item["events"].append((day, EVENT_WORDS[event]))
    if unknown_feed:
        shown = "、".join(names[u] for u in keys if u in unknown_feed)
        missing.append(f"{shown} 有投喂记录找不到主塘，投喂量未计")
    out = []
    for unit, key in keys.items():
        item = per.get(unit)
        if item is None:
            out.append({"key": key, "feed_kg": None, "feed_days": None, "dead_count": None, "events": None})
            continue
        events = []
        for day, word in sorted(item["events"]):
            text = _md(day) + " " + word
            if text not in events:
                events.append(text)
        unknown = unit in unknown_feed
        out.append(
            {
                "key": key,
                "feed_kg": None if unknown else _plain(item["feed"].quantize(Decimal("0.1"), ROUND_HALF_UP)),
                "feed_days": None if unknown else len(item["feed_days"]),
                "dead_count": None if item["dead"] is None else int(item["dead"]),
                "events": "、".join(events) or "无",
            }
        )
    return {"units": out}


def _empty_record() -> dict:
    return {"feed": Decimal(0), "feed_days": set(), "dead": Decimal(0), "events": []}


def _photos(tx, unit_ids: list[str], left: datetime, right: datetime, names: dict[str, str]) -> list[dict]:
    """现场照片：照 quality_report_facts 的照片查询，只取文件编号、拍摄时间、塘；最多 6 张按时间均匀取。"""
    rows = tx.all(
        """SELECT p.asset_id,a.unit_id,c.effective_capture_at
        FROM farm.photo_records p JOIN farm.media_assets media ON media.asset_id=p.asset_id
        AND media.organization_id=p.organization_id JOIN farm.business_records b USING(record_id)
        JOIN farm.record_revisions r ON r.revision_id=b.current_revision_id
        JOIN farm.photo_content_revisions c ON c.revision_id=r.revision_id
        JOIN farm.photo_assignment_revisions a ON a.assignment_id=p.current_assignment_id
        WHERE p.organization_id=%s AND a.unit_id=ANY(%s::uuid[]) AND r.operation<>'VOID'
        AND c.effective_capture_at>=%s AND c.effective_capture_at<%s
        ORDER BY c.effective_capture_at,p.photo_id""",
        (tx.org, unit_ids, left, right),
    )
    rows = sorted(
        (r for r in rows if r.get("effective_capture_at") is not None),
        key=lambda r: (instant(r["effective_capture_at"]), str(r["asset_id"])),
    )
    if len(rows) > MAX_PHOTOS:
        last = len(rows) - 1
        picks = sorted({round(i * last / (MAX_PHOTOS - 1)) for i in range(MAX_PHOTOS)})
        rows = [rows[i] for i in picks]
    return [
        {
            "asset_id": str(r["asset_id"]),
            "taken_at": _clock(r["effective_capture_at"]),
            "unit": names.get(str(r["unit_id"])),
        }
        for r in rows
    ]


def _profiles(tx, unit_ids: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    """塘的面积和当前在养品种（照 insurer_monitor._profile 的口径）。"""
    areas, species = {}, defaultdict(list)
    for row in tx.all(
        """SELECT unit_id,area_value,area_unit FROM farm.production_units
        WHERE organization_id=%s AND unit_id=ANY(%s::uuid[])""",
        (tx.org, unit_ids),
    ):
        value = _plain(row.get("area_value"))
        if value is not None:
            unit = (row.get("area_unit") or "").strip()
            areas[str(row["unit_id"])] = value + (" " + unit if unit else "")
    for row in tx.all(
        """SELECT DISTINCT c.unit_id,b.species FROM farm.unit_cycles c
        JOIN farm.cycle_batch_links l ON l.organization_id=c.organization_id AND l.cycle_id=c.cycle_id
          AND l.valid_until IS NULL
        JOIN iot.production_batches b ON b.batch_id=l.batch_id
        WHERE c.organization_id=%s AND c.unit_id=ANY(%s::uuid[]) AND c.state='OPEN' AND b.species IS NOT NULL
        ORDER BY c.unit_id,b.species""",
        (tx.org, unit_ids),
    ):
        species[str(row["unit_id"])].append(str(row["species"]))
    return areas, {k: "、".join(dict.fromkeys(v)) for k, v in species.items()}


# ---------- 水质 ----------


class _Pond:
    CODES = WATER_CODES

    def __init__(self) -> None:
        self.series = {"do": Series(), "temp": Series(), "ph": Series()}
        self.do = DoCheck()
        self.probes: set[str] = set()

    def hours(self) -> set[datetime]:
        return set().union(*(s.hours() for s in self.series.values()))

    def days(self) -> set[date]:
        return {natural_day(at) for s in self.series.values() for at, _ in s.points}


class _Field(_Pond):
    """地块：土壤四项的合格读数（完整率、有效天数的算法同塘口）。"""

    CODES = SOIL_CODES

    def __init__(self) -> None:
        self.series = {name: Series() for name in SOIL_CODES.values()}
        self.do = None
        self.probes: set[str] = set()


def _read_pond(
    tx,
    job,
    unit_id: str,
    left: datetime,
    right: datetime,
    peaks: PeriodPeaks | None,
    pond: _Pond | None = None,
) -> _Pond:
    pond = _Pond() if pond is None else pond
    sql = "SELECT * FROM farm.ai_report_channel_rows(%s,%s,%s,%s,%s) ORDER BY observed_at_ms,event_id"
    for since, until in _chunks(left, right):
        for row in _stream(tx, sql, (job["job_id"], job["lease_token"], unit_id, _ms(since), _ms(until))):
            code = _code(row)
            name = pond.CODES.get(code)
            if name is None:
                continue
            # 单位与平台指标登记不一致的读数不收（accept_water 不查单位，同 _read_weather）
            registered = METRIC_REGISTRY.get(code)
            if registered is None or (row.get("frozen") or {}).get("unit") != registered.unit:
                continue
            value = accept_water(row)
            if value is None:
                continue
            at = _at(row["observed_at_ms"])
            if not left <= at < right:
                continue
            pond.series[name].add(at, value)
            if name == "do" and pond.do is not None:
                pond.do.add(at, value)
            channel, frozen = row.get("channel") or {}, row.get("frozen") or {}
            probe = channel.get("asset_id") or frozen.get("asset_id") or frozen.get("point_id")
            if probe:
                pond.probes.add(str(probe))
            if peaks is not None:
                peaks.add(unit_id, row, at)
    return pond


def _water_unit(key: str, pond: _Pond, days: list[date]) -> dict:
    do, temp, ph = pond.series["do"], pond.series["temp"], pond.series["ph"]
    out: dict = {"key": key, "valid_days": len(pond.days() & set(days))}
    stat = do.period()
    if stat is None:
        out["do"] = None
    else:
        check = pond.do.finish()
        out["do"] = {
            "mean": _fmt(stat.mean),
            "min": _fmt(stat.minimum),
            "days_ok": check.days_ok,
            "days_judged": check.days_judged,
            "below3_minutes": check.below3_minutes,
            "below3_days": [d.isoformat() for d in check.below3_days],
        }
    stat = temp.period()
    out["temp"] = None if stat is None else {"min": _fmt(stat.minimum), "max": _fmt(stat.maximum)}
    stat = ph.period()
    if stat is None:
        out["ph"] = None
    else:
        low, high = std.PH_RANGE
        days_out = sum(1 for s in ph.daily(natural_day).values() if s.minimum < low or s.maximum > high)
        out["ph"] = {"min": _fmt(stat.minimum), "max": _fmt(stat.maximum), "days_out": days_out}
    return out


def _daily(series: Series, days: list[date], day_of, pick) -> list[str | None]:
    stats = series.daily(day_of)
    return [_fmt(pick(stats[d])) if d in stats else None for d in days]


# ---------- 气象 ----------


class _Weather:
    def __init__(self) -> None:
        self.series = {"temp": Series(), "humidity": Series(), "wind": Series()}
        self.directions: list[Decimal] = []
        self.rain: list[tuple[int, str, datetime, Decimal]] = []  # (版本, 点位, 时刻, 累计读数)
        # 每个气象源版本在本期气象时段里管的那一段：(起, 止]，用来判当天开头 / 结尾缺测
        self.rain_spans: dict[int, tuple[datetime, datetime]] = {}
        self.hours: set[datetime] = set()
        self.weather_days: set[date] = set()
        self.natural_days: set[date] = set()


def _read_weather(
    tx, job, station_id: str, versions: list[dict], start: date, end: date, heartbeat
) -> _Weather:
    out = _Weather()
    lo, hi = weather_bounds(start, end)
    # 自然日完整率要到期末次日 0 点；雨量要期初前最多 1 小时的一条读数作基准
    left_edge = lo - timedelta(seconds=GAP_SECONDS)
    right_edge = datetime.combine(end + timedelta(days=1), time(0), tzinfo=LOCAL)
    first, last = datetime.combine(start, time(0), tzinfo=LOCAL), right_edge
    sql = "SELECT * FROM farm.ai_report_weather_rows(%s,%s,%s,%s,%s,%s) ORDER BY observed_at_ms,event_id"
    for version in versions:
        left = max(_at(int(version["from_ms"])), left_edge)
        right = min(_at(int(version["until_ms"])), right_edge)
        out.rain_spans[int(version["version"])] = (
            max(_at(int(version["from_ms"])), lo),
            min(_at(int(version["until_ms"])), hi),
        )
        for since, until in _chunks(left, right):
            params = (
                job["job_id"],
                job["lease_token"],
                station_id,
                int(version["version"]),
                _ms(since),
                _ms(until),
            )
            for row in _stream(tx, sql, params):
                code = _code(row)
                name = WEATHER_CODES.get(code)
                if name is None:
                    continue
                # 单位与平台指标登记不一致的读数不收（accept_weather 不查单位）
                registered = METRIC_REGISTRY.get(code)
                if registered is None or (row.get("frozen") or {}).get("unit") != registered.unit:
                    continue
                value = accept_weather(row)
                if value is None:
                    continue
                at = _at(row["observed_at_ms"])
                if not left <= at < right:
                    continue
                if name == "rain":
                    point = str((row.get("frozen") or {}).get("point_id"))
                    out.rain.append((int(version["version"]), point, at, value))
                if first <= at < last:
                    # 完整率按整点小时计，先取整到小时（同 Series.hours）
                    out.hours.add(at.astimezone(LOCAL).replace(minute=0, second=0, microsecond=0))
                    out.natural_days.add(natural_day(at))
                if not lo < at <= hi:
                    continue
                out.weather_days.add(weather_day(at))
                if name == "dir":
                    out.directions.append(value)
                elif name != "rain":
                    out.series[name].add(at, value)
        if heartbeat:
            heartbeat()
    return out


def _rain(
    points: list[tuple[int, str, datetime, Decimal]],
    lo: datetime,
    hi: datetime,
    spans: dict[int, tuple[datetime, datetime]] | None = None,
):
    """每个气象源版本取读数最多的一个雨量点位，各自差值后合并。

    spans：各版本在本期气象时段里管的 (起, 止]；没给的版本按整期 (lo, hi] 算。
    某版本的读数在当天开头晚于应有的起点、或在当天结尾早于应有的止点超过 1 小时（设备中途才上线、
    中途断线），这一天的日雨量只是下限，标不完整（设计稿 §7.4 第 5 条）。
    """
    groups: dict[tuple[int, str], list[tuple[datetime, Decimal]]] = defaultdict(list)
    for version, point, at, value in points:
        groups[(version, point)].append((at, value))
    chosen: dict[int, list[tuple[datetime, Decimal]]] = {}
    counts: dict[int, int] = defaultdict(int)  # 每个版本期内有数据的雨量点位数
    for (version, _), rows in sorted(groups.items()):
        if any(lo < at <= hi for at, _ in rows):
            counts[version] += 1
        if version not in chosen or len(rows) > len(chosen[version]):
            chosen[version] = rows
    # 同一版本有多个雨量点位有数据时只用了一个，要在缺数据里说明
    dropped = sum(1 for n in counts.values() if n > 1)
    daily: dict[date, DayRain] = {}
    total = unassigned = Decimal(0)
    resets = 0
    for version, rows in chosen.items():
        rows = sorted(rows, key=lambda r: r[0])
        inside = [r for r in rows if lo < r[0] <= hi]
        if not inside:
            continue
        before = [r for r in rows if r[0] <= lo]
        # 期初前的基准读数：与期内第一条读数相隔不超过 1 小时才用，免得把上期的雨记进来
        feed = inside
        if before and (inside[0][0] - before[-1][0]).total_seconds() <= GAP_SECONDS:
            feed = [before[-1], *inside]
        counter = RainCounter()
        for at, value in feed:
            counter.add(at, value)
        result = counter.finish()
        span_from, span_until = (spans or {}).get(version, (lo, hi))
        edge_days = _edge_gap_days(feed[0][0], feed[-1][0], span_from, span_until)
        for day, item in result.daily.items():
            if day <= weather_day(lo):
                continue
            incomplete = item.incomplete or day in edge_days
            prev = daily.get(day)
            daily[day] = (
                DayRain(prev.mm + item.mm, prev.incomplete or incomplete)
                if prev
                else DayRain(item.mm, incomplete)
            )
        total += sum((item.mm for day, item in result.daily.items() if day > weather_day(lo)), Decimal(0))
        total += result.unassigned
        unassigned += result.unassigned
        resets += result.resets
    return daily, total, unassigned, resets, dropped


def _edge_gap_days(first: datetime, last: datetime, span_from: datetime, span_until: datetime) -> set[date]:
    """一段雨量读数开头和结尾的缺测落在哪个气象日：首条读数晚于当天应有的起点、或末条读数早于当天
    应有的止点超过 1 小时（GAP_SECONDS）。应有的起止 = 当天 20 时分界与版本时段两者里更窄的那个。

    正好 1 小时不算缺测，和读数中间断开的口径一致。版本中途切换时，前后两段之间的雨量本来就不计
    （各版本各自差值），两边各容忍 1 小时，所以最多约 2 小时的雨可能既没算进去也不标。"""
    gap = timedelta(seconds=GAP_SECONDS)
    days: set[date] = set()
    first_day = weather_day(first)
    day_from = datetime.combine(first_day - timedelta(days=1), time(20), tzinfo=LOCAL)
    if first - max(span_from, day_from) > gap:
        days.add(first_day)
    last_day = weather_day(last)
    day_until = datetime.combine(last_day, time(20), tzinfo=LOCAL)
    if min(span_until, day_until) - last > gap:
        days.add(last_day)
    return days


def _period_peak(values: list[str | None], days: list[date], better) -> dict:
    best = None
    for day, value in zip(days, values, strict=True):
        if value is None:
            continue
        if best is None or better(Decimal(value), Decimal(best[0])):
            best = (value, day)
    return {"value": best[0], "day": best[1].isoformat()} if best else {"value": None, "day": None}


def _weather_block(
    w: _Weather, days: list[date], lo: datetime, hi: datetime, crops: list[str] = ()
) -> tuple[dict | None, dict]:
    """返回（weather 快照, 供回顾和标准用的事实）。

    crops：本基地地块的作物编码（去重、按 COLD_RULE_CROPS 认）；有低温判断的作物按日最低气温记作物低温。
    """
    temp, wind = w.series["temp"], w.series["wind"]
    daily_rain, total, unassigned, resets, dropped = _rain(w.rain, lo, hi, w.rain_spans)
    used = {
        "rain_points_dropped": dropped,
        "temp": bool(temp.points),
        "wind": bool(wind.points),
        "rain": bool(daily_rain) or total > 0,
        "any": bool(w.weather_days & set(days)),
    }
    if not used["any"]:
        return None, used
    tmax = _daily(temp, days, weather_day, lambda s: s.maximum)
    tmin = _daily(temp, days, weather_day, lambda s: s.minimum)
    tmean = _daily(temp, days, weather_day, lambda s: s.mean)
    wind_max = _daily(wind, days, weather_day, lambda s: s.maximum)
    rain = [
        {"mm": _fmt(daily_rain[d].mm), "incomplete": daily_rain[d].incomplete} if d in daily_rain else None
        for d in days
    ]
    hazards, rain_hits, wind_hits, hot_hits = [], defaultdict(list), defaultdict(list), []
    crop_hits: dict[str, list[date]] = defaultdict(list)  # 档名 → 日子（作物低温，按出现顺序）
    for i, day in enumerate(days):
        item = daily_rain.get(day)
        if item is not None:
            grade = rain_grade(item.mm)
            if grade in HAZARD_RAIN:
                mm = _fmt(item.mm)
                text = f"日雨量 {mm} mm" + ("（当日数据不完整）" if item.incomplete else "")
                hazards.append(
                    {
                        "day": day.isoformat(),
                        "label": grade,
                        "text": text,
                        "standard": std.STANDARDS["RAIN"][0],
                    }
                )
                rain_hits[grade].append((day, mm))
        if wind_max[i] is not None:
            speed = Decimal(wind_max[i])
            level = wind_grade(speed)
            if level is not None:
                grade = wind_grade_text(speed)
                hazards.append(
                    {
                        "day": day.isoformat(),
                        "label": "大风",
                        "text": f"瞬时最大风速 {wind_max[i]} m/s，参照 {grade}",
                        "standard": std.STANDARDS["WIND"][0],
                    }
                )
                # 键为（级别, 写法）：“12 级”排在“12 级以上”前面
                wind_hits[(level, grade)].append(day)
        if tmax[i] is not None and Decimal(tmax[i]) >= std.HOT_DAY:
            hazards.append(
                {
                    "day": day.isoformat(),
                    "label": "高温日",
                    "text": f"日最高气温 {tmax[i]} ℃",
                    "standard": std.STANDARDS["HOT"][0],
                }
            )
            hot_hits.append(day)
        # 作物低温（设计稿 §9.1）：用印出来的日最低气温判，与表格、图对得上
        if tmin[i] is not None:
            for crop in crops:
                label = crop_cold(crop, day, Decimal(tmin[i]))
                if label is None:
                    continue
                if crop == std.TOMATO_CROP:
                    label = std.CROP_COLD_NAMES[crop] + label  # 圣女果轻霜冻……
                    standard = std.STANDARDS["TOMATO_FROST"][0]
                else:
                    standard = std.CROP_COLD[crop][1]
                hazards.append(
                    {
                        "day": day.isoformat(),
                        "label": label,
                        "text": f"日最低气温 {tmin[i]} ℃",
                        "standard": standard,
                    }
                )
                crop_hits[label].append(day)
    humidity = w.series["humidity"].period()
    # 期内平均气温 = 各气象日日平均的平均（每天同权，不受各天读数多少影响）
    day_means = [stat.mean for day, stat in temp.daily(weather_day).items() if day in set(days)]
    temp_mean = sum(day_means, Decimal(0)) / len(day_means) if day_means else None
    block = {
        "days": [d.isoformat() for d in days],
        "valid_days": len(w.weather_days & set(days)),
        "tmax": tmax,
        "tmin": tmin,
        "tmean": tmean,
        "wind_max": wind_max,
        "rain": rain,
        "rain_total": _fmt(total) if used["rain"] else None,
        "rain_days": sum(1 for d in days if d in daily_rain and rain_grade(daily_rain[d].mm))
        if used["rain"]
        else None,
        "rain_unassigned": _fmt(unassigned) if used["rain"] else None,
        "rain_resets": resets if used["rain"] else None,
        "humidity_mean": _fmt(humidity.mean, 0) if humidity else None,
        "temp_mean": _fmt(temp_mean),
        "tmax_period": _period_peak(tmax, days, lambda a, b: a > b),
        "tmin_period": _period_peak(tmin, days, lambda a, b: a < b),
        "wind_max_period": _period_peak(wind_max, days, lambda a, b: a > b),
        "wind_rose": [str(v) for v in rose] if (rose := wind_rose(w.directions)) else None,
        "hazards": hazards,
    }
    used.update(rain_hits=rain_hits, wind_hits=wind_hits, hot_hits=hot_hits, crop_hits=crop_hits)
    return block, used


# ---------- 种植记录 ----------


def _planting_block(rows: list[dict], keys: dict[str, str]) -> dict:
    """种植记录（数据约定 D）：rows 已按发生时间新的在前、不含作废的（planting_records.period_items）。"""
    counts: dict[str, int] = {}
    for kind in planting_records.TYPE_LABELS:
        found = sum(1 for r in rows if r.get("record_type") == kind)
        if found:
            counts[planting_records.TYPE_LABELS[kind]] = found
    items = []
    for row in rows[:MAX_PLANTING]:
        parts = (row.get("material_name"), row.get("material_amount"))
        material = " ".join(str(v).strip() for v in parts if v and str(v).strip())
        items.append(
            {
                "day": natural_day(instant(row["occurred_at"])).isoformat(),
                "unit": keys.get(str(row["unit_id"])),
                "type": planting_records.TYPE_LABELS.get(row.get("record_type"), "其他"),
                "note": (row.get("note") or "").strip() or None,
                "material": material or None,
            }
        )
    return {"counts": counts, "items": items, "omitted": max(len(rows) - MAX_PLANTING, 0)}


# ---------- 土壤 ----------


def _range(series: Series, places: int) -> dict | None:
    stat = series.period()
    if stat is None:
        return None
    return {
        "mean": _fmt(stat.mean, places),
        "min": _fmt(stat.minimum, places),
        "max": _fmt(stat.maximum, places),
    }


# 一个地块的探头各项（没开读数时都为空）
SOIL_PROBE_KEYS = ("valid_days", "temp", "humidity", "ec", "ph", "drought")


def _soil_unit(key: str, field: _Field, profile: dict, days: list[date]) -> dict:
    """一个地块的土壤四项（整期均值和范围）、pH 档位（按整期平均的显示值）、干旱各档天数。"""
    out: dict = {"key": key, "valid_days": len(field.days() & set(days))}
    for name in ("temp", "humidity", "ec", "ph"):
        out[name] = _range(field.series[name], SOIL_PLACES[name])
    if out["ph"] is not None:
        out["ph"]["band"] = soil_ph_band(Decimal(out["ph"]["mean"]))
    texture, capacity = profile.get("soil_texture"), number(profile.get("field_capacity_pct"))
    out["drought"] = None
    # 没填土壤质地或田间持水量的地块不判干旱（只列实测值）；有档案但整期没有湿度读数也不判
    if (
        texture in std.DROUGHT_SHIFT
        and capacity is not None
        and capacity > 0
        and field.series["humidity"].points
    ):
        counts = dict.fromkeys(std.DROUGHT_LEVELS, 0)
        for day, stat in field.series["humidity"].daily(natural_day).items():
            if day in set(days):
                grade = drought_grade(Decimal(_fmt(stat.mean)), capacity, texture)
                if grade is not None:
                    counts[grade] += 1
        out["drought"] = {
            "days": counts,
            "texture": std.SOIL_TEXTURES[texture],
            "capacity": _fmt(capacity),
        }
    return out


# ---------- 主流程 ----------


def extract(tx, job: dict, *, heartbeat=None, on_context=None) -> dict | None:
    """读一期数据，生成报告快照（数据约定 B，不含 ai）；整期一条合格读数都没有时返回 None。

    on_context：给了就把本次读到的 ai_report_context 原样交给它（生成任务据此取版本的塘口范围）。
    """
    context = tx.one("SELECT farm.ai_report_context(%s,%s) AS value", (job["job_id"], job["lease_token"]))[
        "value"
    ]
    if on_context is not None:
        on_context(context)
    # 摄像头照片（CAMERA）在报告里没有对应的一节，不记进快照：096 按“快照种类是授权种类的子集”判可见，
    # 记了它，之后取消这一勾（或回退 148）这条授权下的报告就会对保险公司全部消失
    categories = [str(c) for c in context.get("categories") or [] if str(c) != "CAMERA"]
    opened = set(categories)
    readings, weather_on = "READINGS" in opened, "WEATHER" in opened
    start, end = date.fromisoformat(str(job["period_start"])), date.fromisoformat(str(job["period_end"]))
    days = _days(start, end)
    left = datetime.combine(start, time(0), tzinfo=LOCAL)
    right = datetime.combine(end + timedelta(days=1), time(0), tzinfo=LOCAL)

    # 塘口在前、地块在后，各自按名称排；塘口键 u1…、代称塘口A…，地块键 f1…、代称地块A…
    # （没有 unit_type 的旧 context 一律当塘口，塘口报告的键和代称与一期相同）
    ordered = sorted(context.get("units") or [], key=lambda u: (str(u.get("name")), str(u["unit_id"])))
    pond_units = [u for u in ordered if u.get("unit_type") != "FIELD"]
    field_units = [u for u in ordered if u.get("unit_type") == "FIELD"]
    raw_units = pond_units + field_units
    keys = {str(u["unit_id"]): f"u{i + 1}" for i, u in enumerate(pond_units)}
    keys.update({str(u["unit_id"]): f"f{i + 1}" for i, u in enumerate(field_units)})
    aliases = {str(u["unit_id"]): _alias(i) for i, u in enumerate(pond_units)}
    aliases.update({str(u["unit_id"]): _alias(i, "地块") for i, u in enumerate(field_units)})
    names = {str(u["unit_id"]): str(u.get("name")) for u in raw_units}
    profiles = {str(u["unit_id"]): u for u in field_units}
    unit_ids = list(keys)
    pond_ids = [str(u["unit_id"]) for u in pond_units]
    field_ids = [str(u["unit_id"]) for u in field_units]

    station = context.get("station") or {}
    station_id = str(station.get("station_id") or job.get("station_id"))
    # 预警：塘口、地块的单元预警加本基地的天气预警
    alert_rows = _alerts(tx, unit_ids, station_id, left, right) if "ALERTS" in opened else None
    peaks = PeriodPeaks(alert_rows, left, right) if alert_rows else None

    ponds: dict[str, _Pond] = {}
    if readings:
        for unit_id in pond_ids:
            ponds[unit_id] = _read_pond(tx, job, unit_id, left, right, peaks)
            if heartbeat:
                heartbeat()
        for unit_id in field_ids:
            ponds[unit_id] = _read_pond(tx, job, unit_id, left, right, peaks, _Field())
            if heartbeat:
                heartbeat()
    if peaks is not None and readings:
        peaks.apply()  # 跨出本期的预警：峰值改为本期内的最差值

    lo, hi = weather_bounds(start, end)
    versions = list(context.get("weather_versions") or [])
    # 本期窗口里没有任何一个指定了测点的气象来源版本：这个基地没有气象站（不是“有站但缺数据”）
    has_station = any(v.get("observed_point_ids") for v in versions)
    weather = None
    if weather_on:
        weather = _read_weather(
            tx,
            job,
            station_id,
            versions,
            start,
            end,
            heartbeat,
        )

    # 整期一条合格读数都没有（塘口、地块、气象站合计）：不出报告
    water_days = set().union(*(ponds[u].days() for u in pond_ids if u in ponds)) & set(days)
    soil_days = set().union(*(ponds[u].days() for u in field_ids if u in ponds)) & set(days)
    weather_days = (weather.weather_days & set(days)) if weather else set()
    if not water_days and not soil_days and not weather_days:
        return None
    first_day = min(water_days | soil_days | weather_days)

    missing: list[str] = []
    review: list[str] = []
    standards: list[dict] = []

    payload: dict = {
        "schema": SCHEMA,
        "kind": job["kind"],
        "index": int(job["index"]),
        "period": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "data_from": first_day.isoformat() if first_day > start else None,
        },
        "categories": categories,
        "station_name": station.get("name"),
    }

    # 塘口和地块一览（地块的“品种”放作物名）
    areas, species = _profiles(tx, unit_ids)
    crops = [
        code
        for code in std.COLD_RULE_CROPS_ORDER
        if any(str(profiles[u].get("crop_code")) == code for u in field_ids)
    ]
    weather_block, weather_used = (
        _weather_block(weather, days, lo, hi, crops) if weather is not None else (None, {})
    )
    shared_station = weather_on and weather_block is not None
    unit_rows = []
    for unit_id in unit_ids:
        field = unit_id in profiles
        row = {
            "key": keys[unit_id],
            "type": "FIELD" if field else "POND",
            "alias": aliases[unit_id],
            "name": names[unit_id],
            "species": (profiles[unit_id].get("crop_name") or None) if field else species.get(unit_id),
            "area": areas.get(unit_id),
            "devices": None,
        }
        if "DEVICES" in opened:
            parts = []
            if unit_id in ponds and ponds[unit_id].probes:
                word = "土壤探头" if field else "水质探头"
                parts.append(f"{word} {len(ponds[unit_id].probes)}")
            if shared_station:
                parts.append(WEATHER_LABEL + "（共用）")
            row["devices"] = "、".join(parts) or None
        unit_rows.append(row)
    payload["units"] = unit_rows

    # 完整率（READINGS）：从期初算起，早期断数也算缺；只有全部来源都晚开始时，
    # 才按整个基地的“本期数据自”那天（first_day）算起，不按每个塘自己的第一天
    if readings:
        rows, have_all, total_all = [], 0, 0
        for unit_id, unit_row in zip(unit_ids, unit_rows, strict=True):
            pond = ponds[unit_id]
            hours = pond.hours()
            own_days = pond.days() & set(days)
            # 整期一条合格读数都没有的塘：本行和图 1 写“无数据”（§6.6），格子留白；
            # 但整体完整率按 0 计入（应有小时照常算、有数据小时为 0），不让它从分母里消失。
            # 取数上下文认不出塘口有没有绑水质探头（探头只能从合格读数里看出来），
            # 所以授权范围内的每口塘一律计入整体
            since = first_day if own_days else end + timedelta(days=1)
            daily, overall = completeness(hours, start, end, since)
            have, total = _coverage(hours, start, end, first_day)
            have_all, total_all = have_all + have, total_all + total
            unit_row["completeness"] = _fmt(overall)
            rows.append(
                {
                    "key": keys[unit_id],
                    "label": names[unit_id],
                    "daily": [_fmt(daily[d]) for d in days],
                    "overall": _fmt(overall),
                }
            )
            if own_days:
                _missing_row(missing, names[unit_id], daily, days, own_days)
            else:
                missing.append(f"{names[unit_id]} 整期无数据")
        if weather_on and has_station:
            since = first_day if weather.natural_days else end + timedelta(days=1)
            daily, overall = completeness(weather.hours, start, end, since)
            have, total = _coverage(weather.hours, start, end, since)
            have_all, total_all = have_all + have, total_all + total
            rows.append(
                {
                    "key": "weather",
                    "label": WEATHER_LABEL,
                    "daily": [_fmt(daily[d]) for d in days],
                    "overall": _fmt(overall),
                }
            )
            _missing_row(missing, WEATHER_LABEL, daily, days, weather.natural_days)
        elif weather_on:
            # 没有气象站：不出完整率行、不计入整体，只说明一句
            missing.append(NO_STATION)
        payload["completeness"] = {
            "days": [d.isoformat() for d in days],
            "overall": _percent(have_all, total_all),
            "rows": rows,
        }
    elif weather_on and weather_block is None:
        missing.append(WEATHER_LABEL + " 本期无数据" if has_station else NO_STATION)

    # 气象
    if weather_on:
        payload["weather"] = weather_block
        if weather_block is not None:
            if weather_used["rain_points_dropped"]:
                missing.append(WEATHER_LABEL + " 有多个雨量点位同时有数据，只用了其中读数最多的一个")
            for grade, hits in weather_used["rain_hits"].items():
                review.append(
                    f"{grade} {len(hits)} 天（" + "；".join(f"{_md(d)}，{mm} mm" for d, mm in hits) + "）"
                )
            for level, grade in sorted(weather_used["wind_hits"]):
                hits = weather_used["wind_hits"][(level, grade)]
                review.append(f"瞬时最大风速参照 {grade} {len(hits)} 天（" + "、".join(map(_md, hits)) + "）")
            if weather_used["hot_hits"]:
                hits = weather_used["hot_hits"]
                review.append(f"高温日 {len(hits)} 天（" + "、".join(map(_md, hits)) + "）")
            for label, hits in weather_used["crop_hits"].items():
                review.append(f"{label} {len(hits)} 天（" + "、".join(map(_md, hits)) + "）")

    # 水质
    water_used = {"do": False, "ph": False}
    if readings and pond_ids:
        water_units = []
        do_min, temp_mean = {}, {}
        for unit_id in pond_ids:
            pond = ponds[unit_id]
            key = keys[unit_id]
            item = _water_unit(key, pond, days)
            water_units.append(item)
            if pond.series["do"].points:
                water_used["do"] = True
                do_min[key] = _daily(pond.series["do"], days, natural_day, lambda s: s.minimum)
                below = item["do"]["below3_days"]
                if below:
                    shown = "、".join(_md(date.fromisoformat(d)) for d in below)
                    review.append(f"溶解氧低于 3 mg/L {len(below)} 天（{names[unit_id]}，{shown}）")
            if pond.series["temp"].points:
                temp_mean[key] = _daily(pond.series["temp"], days, natural_day, lambda s: s.mean)
            if pond.series["ph"].points:
                water_used["ph"] = True
                if item["ph"]["days_out"]:
                    low, high = std.PH_RANGE
                    review.append(f"pH 超出 {low}–{high} {item['ph']['days_out']} 天（{names[unit_id]}）")
        payload["water"] = (
            {
                "units": water_units,
                "days": [d.isoformat() for d in days],
                "do_daily_min": do_min,
                "temp_daily_mean": temp_mean,
            }
            if water_days
            else None
        )

    # 土壤（地块）：基地有地块、授权开了读数或“报告和检测资料”才出现。
    # 开了读数：探头四项、干旱、pH、湿度曲线；有地块但整期没有探头数据也没有化验值时为 null。
    # 只开了“报告和检测资料”：探头各项为空、不读探头，只列化验值和没填日期的份数（一节总是出现）。
    soil_used = {"drought": False, "ph": False, "npk": False}
    labs_on = "DOCUMENTS" in opened
    if field_ids and (readings or labs_on):
        soil_units, humidity_mean = [], {}
        for unit_id in field_ids:
            key = keys[unit_id]
            if not readings:
                soil_units.append(dict.fromkeys(SOIL_PROBE_KEYS, None) | {"key": key})
                continue
            field = ponds[unit_id]
            item = _soil_unit(key, field, profiles[unit_id], days)
            soil_units.append(item)
            if field.series["humidity"].points:
                humidity_mean[key] = _daily(field.series["humidity"], days, natural_day, lambda s: s.mean)
            if item["drought"] is not None:
                soil_used["drought"] = True
                hit = [f"{n} {c} 天" for n, c in item["drought"]["days"].items() if c]
                if hit:
                    review.append(f"{names[unit_id]} 参照干旱等级：" + "、".join(hit))
            if item["ph"] is not None:
                soil_used["ph"] = True
                if item["ph"]["band"] != std.SOIL_PH_OK:
                    review.append(
                        f"{names[unit_id]} 土壤 pH 平均 {item['ph']['mean']}，参照{item['ph']['band']}"
                    )
        rain_days = None
        # 降雨日画灰底：要开了天气、有气象站雨量数据；没有就不画、图注也不提
        if readings and weather_on and weather_block is not None and weather_used["rain"]:
            rain_days = [
                bool(r and (number(r.get("mm")) or Decimal(0)) >= std.RAIN_GRADES[0][0])
                for r in weather_block["rain"]
            ]
        # 氮磷钾化验值（三期）：开了“报告和检测资料”才取；每个地块取报告期结束日及以前最近的一次，
        # 是否“已超过一年”按报告期结束日算（重新生成结果不变）；没填采样日期的化验单不取，只计份数
        undated = None
        if labs_on:
            visibility = quality_reports.lab_visibility_sql(tx, "d")
            for unit_id, item in zip(field_ids, soil_units, strict=True):
                item["nutrients"] = _nutrients(
                    soil_nutrient_reads.latest(tx, unit_id, visibility=visibility, as_of=end, today=end)
                )
                if item["nutrients"] is not None:
                    soil_used["npk"] = True
            undated = soil_nutrient_reads.undated_count(tx, field_ids, visibility=visibility)
        block = {
            "units": soil_units,
            "days": [d.isoformat() for d in days],
            "humidity_daily_mean": humidity_mean,
            "rain_days": rain_days,
        }
        if labs_on:
            block["undated_lab_count"] = undated
        payload["soil"] = block if not readings or soil_days or soil_used["npk"] or undated else None

    # 预警
    if alert_rows is not None:
        from .alert_settings import _metric_lookup

        metrics = _metric_lookup()
        items, per_unit = [], defaultdict(int)
        for row in alert_rows:
            unit_id = row["unit_id"]
            weather_alert = row.get("kind") == "WEATHER"
            if not weather_alert:
                per_unit[unit_id] += 1
            unit_type = "FIELD" if unit_id in profiles else ("POND" if unit_id else None)
            items.append(
                {
                    "opened_at": _clock(row["triggered_at"]),
                    "unit": WHOLE_BASE if weather_alert else names.get(unit_id),
                    "key": None if weather_alert else keys.get(unit_id),
                    "type": type_label(row.get("kind") or "WATER", unit_type, row.get("hazard")),
                    "text": _alert_text(row, metrics),
                    "severity": SEVERITY.get(row.get("severity"), "预警"),
                    "handled_at": _clock(row.get("handled_at")),
                    "measures": measure_labels(row.get("measures")),
                }
            )
        payload["alerts"] = {
            "total": len(items),
            "handled": sum(1 for i in items if i["handled_at"]),
            "items": items,
        }
        for unit_id, unit_row in zip(unit_ids, unit_rows, strict=True):
            # 天气预警不计入任何单元；地块的土壤预警、设备离线照实计
            unit_row["alerts"] = per_unit.get(unit_id, 0)

    # 养殖记录（塘口）、种植记录（地块）、照片
    if "RECORDS" in opened:
        pond_keys = {u: keys[u] for u in pond_ids}
        payload["records"] = _records_block(_records(tx, pond_ids, left, right), pond_keys, names, missing)
        if field_ids:
            payload["planting"] = _planting_block(
                planting_records.period_items(tx, field_ids, left, right), keys
            )
    if "PHOTOS" in opened:
        payload["photos"] = _photos(tx, unit_ids, left, right, names)

    # 本期用到的标准
    if readings and (water_used["do"] or water_used["ph"]):
        use = "、".join(n for n, on in (("溶解氧", water_used["do"]), ("pH", water_used["ph"])) if on)
        standards.append(_standard("WATER", use))
    if weather_block is not None:
        if weather_used["rain"]:
            standards.append(_standard("RAIN", "日雨量"))
            standards.append(_standard("RAIN_QC", "雨量界限值检查"))
        if weather_used["wind"]:
            standards.append(_standard("WIND", "风速"))
        if weather_used["temp"]:
            standards.append(_standard("HOT", "高温日"))
            for crop in crops:
                if crop == std.TOMATO_CROP:
                    standards.append(_standard("TOMATO_FROST", "圣女果霜冻（番茄）"))
                else:
                    _line, code, name = std.CROP_COLD[crop]
                    standards.append(
                        {"code": code, "name": name, "use": f"{std.CROP_COLD_NAMES[crop]}寒害临界温度"}
                    )
        standards.append(_standard("DAY", "20 时分日"))
    if soil_used["drought"]:
        standards.append(_standard("DROUGHT", "土壤干旱（参照）"))
    if soil_used["ph"]:
        standards.append(_standard("SOIL_PH", "土壤酸碱度分档（参照）"))
    if soil_used["npk"]:
        standards.append(_standard("NPK", "氮磷钾分级"))

    payload["review"] = review
    payload["missing"] = missing
    payload["standards"] = standards
    return payload


def _nutrients(latest: dict) -> dict | None:
    """结构 B → 快照里的 nutrients（数据约定 C）；没有可用的化验值为 None。"""
    if not latest.get("available"):
        return None
    return {
        "sampled_on": latest.get("sampled_on"),
        "institution": latest.get("institution"),
        "stale": bool(latest.get("stale")),
        "items": [
            {
                "code": i["code"],
                "name": i["name"],
                "value": i["value_text"],
                "grade": i["grade"],
                "grade_label": i["grade_label"],
            }
            for i in latest.get("items") or []
        ],
    }


def _standard(key: str, use: str) -> dict:
    code, name = std.STANDARDS[key]
    return {"code": code, "name": name, "use": use}


def _missing_row(missing: list[str], label: str, daily: dict, days: list[date], seen: set[date]) -> None:
    """缺数据说明：整期没数据、某天没数据、某天完整率低于 95%。"""
    if not (seen & set(days)):
        missing.append(f"{label} 本期无数据")
        return
    empty = [d for d in days if daily[d] is not None and daily[d] == 0]
    low = [d for d in days if daily[d] is not None and 0 < daily[d] < LOW_RATE]
    if empty:
        missing.append(f"{label} {_day_list(empty)} 无数据")
    if low:
        missing.append(f"{label} {_day_list(low)} 完整率低于 95%")
