"""基地气象站实测：七项最新读数和近 24 小时雨量（地块底座第 2 期 Task 4）。

取数分两次调 farm.station_weather_rows（第 4 参数点名指标）：雨量单独取过去 24 小时，其余六项只取过去
6 小时（再早的按状态规则本来就是“无数据”）。分开取是因为函数一次最多 12000 行、超出只留最新的，
白名单全部指标按 30 秒一条 24 小时就会超，雨量会被截得只剩最近几小时。函数不按来源和质量筛，这里用一期的
ai_report_stats.accept_weather 只收真实设备上报的合格读数；雨量差值用一期的 ai_report_rain.RainCounter。
测点只看基地气象站的当前配置，改过配置后历史跟着变，这是预期行为。
公司自己的大屏和小程序另要二氧化碳（extras）：有的气象站才带这一路，近 6 小时有合格读数才多出一项，
没有时不占格子；保险侧不取，仍是固定七项。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from huahai_iot.metrics import METRIC_REGISTRY

from . import weather_rows_cache
from .ai_report_rain import GAP_SECONDS, LOCAL, RainCounter
from .ai_report_stats import accept_weather
from .alert_settings import _num
from .device_board import DELAYED_AFTER, OFFLINE_AFTER
from .weather import target

ITEMS = (
    ("air_temp", 41101),
    ("humidity", 41102),
    ("pressure", 41103),
    ("wind_speed", 41104),
    ("wind_dir", 41115),
    ("rain_24h", 41117),
    ("light", 41105),
)
# 有的气象站才带的项，只给公司自己看；排在七项后面
EXTRA_ITEMS = (("co2", 41107),)
RAIN_LABEL = "近 24 小时雨量"
RAIN_CODE = 41117
WINDOW = timedelta(hours=24)
# farm.station_weather_rows 一次最多给 12000 行，超出时只留最新的：正好这么多行时较早的读数可能被截掉
ROW_CAP = 12000
DIRECTIONS = (
    "北",
    "北东北",
    "东北",
    "东东北",
    "东",
    "东东南",
    "东南",
    "南东南",
    "南",
    "南西南",
    "西南",
    "西西南",
    "西",
    "西西北",
    "西北",
    "北西北",
)
_SECTOR = Decimal("22.5")
_ONE_DECIMAL = Decimal("0.1")
_CODES = {code: name for name, code in (*ITEMS, *EXTRA_ITEMS)}
# 指标编码 → 项名（天气预警按编码取读数，四期 Task 4）
CODE_NAMES = dict(_CODES)


def direction_text(degrees: Decimal) -> str:
    """角度换成 16 方位中文；北为 0°，每方位 22.5°，方位中线两侧各 11.25°。"""
    angle = degrees % 360
    if angle < 0:  # Decimal 取余跟被除数同号
        angle += 360
    return DIRECTIONS[int((angle + _SECTOR / 2) // _SECTOR) % 16]


def _at(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, UTC)


def _iso(at: datetime) -> str:
    return at.astimezone(LOCAL).isoformat()


def _state(age: timedelta) -> str:
    if age <= DELAYED_AFTER:
        return "AVAILABLE"
    if age <= OFFLINE_AFTER:
        return "STALE"
    return "NO_DATA"


def _item(name: str, code: int) -> dict:
    metric = METRIC_REGISTRY[code]  # 各项都在平台指标登记里，标签和单位以登记为准
    unit = None if name == "wind_dir" else metric.unit
    label = RAIN_LABEL if name == "rain_24h" else metric.name
    item = {
        "code": name,
        "label": label,
        "value_text": None,
        "unit": unit,
        "observed_at": None,
        "state": "NO_DATA",
    }
    if name == "rain_24h":
        item["incomplete"] = False
    return item


def _accepted(rows: list[dict], start: datetime, now: datetime):
    """逐行筛出这里登记的各项合格读数：(项, 测点, 时刻, 数值)。"""
    for row in rows:
        frozen = row.get("frozen") or {}
        try:
            code = int(frozen.get("metric_code"))
        except (TypeError, ValueError):
            continue
        name = _CODES.get(code)
        registered = METRIC_REGISTRY.get(code)
        # 单位与平台指标登记不一致的读数不收（accept_weather 不查单位，同一期报告的取数）
        if name is None or registered is None or frozen.get("unit") != registered.unit:
            continue
        value = accept_weather(row)
        if value is None:
            continue
        try:
            at = _at(int(row["observed_at_ms"]))
        except (KeyError, TypeError, ValueError):
            continue
        if start <= at <= now:
            yield name, str(frozen.get("point_id")), at, value


def _rain_result(
    points: dict[str, list[tuple[datetime, Decimal]]],
    start: datetime,
    now: datetime,
    truncated: bool,
) -> tuple[Decimal, bool, datetime] | None:
    """近 24 小时雨量：取读数最多的一个雨量测点，相邻差值合计（RainCounter）。
    返回 (雨量, 是否不完整, 最新读数时刻)；合格读数不到 2 条返回 None。"""
    if not points:
        return None
    readings = sorted(max(points.values(), key=len), key=lambda r: r[0])
    if len(readings) < 2:
        return None
    latest = readings[-1][0]
    counter = RainCounter()
    for at, value in readings:
        counter.add(at, value)
    result = counter.finish()
    gap = timedelta(seconds=GAP_SECONDS)
    incomplete = (
        truncated
        or result.rejected > 0
        or result.unassigned > 0
        or any(day.incomplete for day in result.daily.values())
        # 窗口开头或结尾超过 1 小时没有读数，也算中断
        or readings[0][0] - start > gap
        or now - latest > gap
    )
    return result.total.quantize(_ONE_DECIMAL, rounding=ROUND_HALF_UP), bool(incomplete), latest


def _rain(
    item: dict,
    points: dict[str, list[tuple[datetime, Decimal]]],
    start: datetime,
    now: datetime,
    truncated: bool,
) -> None:
    found = _rain_result(points, start, now, truncated)
    if found is None:
        return
    total, incomplete, latest = found
    state = _state(now - latest)
    if state == "NO_DATA":
        return
    item.update(value_text=format(total, "f"), observed_at=_iso(latest), state=state, incomplete=incomplete)


def accepted(rows: Iterable[dict], start: datetime, now: datetime):
    """七项里 [start, now] 的合格读数：(项名, 测点, 时刻, 数值)。
    天气预警（weather_alert_rules）用同一筛法。"""
    return _accepted(list(rows), start, now)


def rain_total(
    rows: Iterable[dict], *, now: datetime, truncated: bool | None = None
) -> tuple[Decimal | None, bool]:
    """近 24 小时雨量和“是否不完整”（与“气象实测”的雨量同一算法）；合格读数不到 2 条时返回 (None, False)。

    truncated：这次取数是否可能被截断；不给时按 rows 总行数是否到了 ROW_CAP 判。
    """
    if now.tzinfo is None:
        raise ValueError("now 必须带时区")
    rows = list(rows)
    truncated = len(rows) >= ROW_CAP if truncated is None else truncated
    start = now - WINDOW
    points: dict[str, list[tuple[datetime, Decimal]]] = defaultdict(list)
    for name, point, at, value in _accepted(rows, start, now):
        if name == "rain_24h":
            points[point].append((at, value))
    found = _rain_result(points, start, now, truncated)
    if found is None:
        return None, False
    return found[0], found[1]


def summarize(rows: Iterable[dict], *, now: datetime, rain_truncated: bool | None = None) -> list[dict]:
    """七项按固定顺序；最新合格读数 30 分钟内 AVAILABLE，6 小时内 STALE，否则 NO_DATA。
    rows 里有 EXTRA_ITEMS 的读数且还没到 NO_DATA 时，接在七项后面。

    rain_truncated：雨量那次取数是否可能被截断；不给时按 rows 总行数是否到了 ROW_CAP 判。
    """
    if now.tzinfo is None:
        raise ValueError("now 必须带时区")
    rows = list(rows)
    truncated = len(rows) >= ROW_CAP if rain_truncated is None else rain_truncated
    start = now - WINDOW
    latest: dict[str, tuple[datetime, Decimal]] = {}
    rain: dict[str, list[tuple[datetime, Decimal]]] = defaultdict(list)
    for name, point, at, value in _accepted(rows, start, now):
        if name == "rain_24h":
            rain[point].append((at, value))
        elif name not in latest or at >= latest[name][0]:
            latest[name] = (at, value)
    items = []
    for name, code in ITEMS:
        item = _item(name, code)
        if name == "rain_24h":
            _rain(item, rain, start, now, truncated)
        elif name in latest:
            at, value = latest[name]
            state = _state(now - at)
            if state != "NO_DATA":
                text = direction_text(value) if name == "wind_dir" else _num(value)
                item.update(value_text=text, observed_at=_iso(at), state=state)
        items.append(item)
    for name, code in EXTRA_ITEMS:
        if name in latest:
            at, value = latest[name]
            state = _state(now - at)
            if state != "NO_DATA":
                items.append(
                    {**_item(name, code), "value_text": _num(value), "observed_at": _iso(at), "state": state}
                )
    return items


def station_rows(tx, station_id, now: datetime, window: timedelta, codes: list[int]) -> list[dict]:
    """[now - window, now] 这个基地气象站的读数（farm.station_weather_rows 原样，不筛来源和质量）。

    窗口超过 1 小时时经 weather_rows_cache 分段缓存，只补查新的一小段；迟到 10 分钟内的读数照常补上，
    更晚的最晚约 1 小时 10 分钟后补上（见该模块说明）。缓存按气象来源的版本和测点分开，改了测点就是另一份。"""
    until_ms = int(now.timestamp() * 1000) + 1  # 函数按 observed_at_ms < until_ms 取，包含 now 这一刻
    since_ms = until_ms - int(window.total_seconds() * 1000)

    def fetch(start: int, end: int) -> list[dict]:
        return tx.all(
            "SELECT * FROM farm.station_weather_rows(%s,%s,%s,%s::integer[]) "
            "ORDER BY observed_at_ms,event_id",
            (station_id, start, end, codes),
        )

    if not weather_rows_cache.wanted(since_ms, until_ms):
        return fetch(since_ms, until_ms)
    return weather_rows_cache.rows(_cache_key(tx, station_id, codes, "observed"), since_ms, until_ms, fetch)


def _cache_key(tx, station_id, codes: list[int], purpose: str) -> tuple:
    """气象读数缓存按 (公司, 基地, 指标, 气象来源版本, 测点, 用途) 分份。
    走势图单独一份：第一次取 7 天可能很慢，不能让大屏和预警排在它后面等。"""
    source = tx.one(
        "SELECT version, observed_point_ids FROM farm.alert_weather_sources "
        "WHERE organization_id=%s AND station_id=%s",
        (tx.org, station_id),
    ) or {}
    points = tuple(sorted(str(p) for p in source.get("observed_point_ids") or ()))
    codes_key = tuple(sorted(int(c) for c in codes))
    return (str(tx.org), str(station_id), codes_key, source.get("version"), points, purpose)


def read(tx, station_id, *, now: datetime | None = None, extras: bool = False) -> dict:
    """“气象实测”：基地没配气象站测点时 configured=false、items 为空。公司侧传 extras=True，保险侧不传。

    可见性同基地天气（weather.target）：要“看天气”，能看这个基地或其中任一单元即可。
    """
    station = target(tx, station_id)
    return observed(
        tx, station_id, now=now or datetime.now(UTC), station_name=station.get("name"), extras=extras
    )


def observed(tx, station_id, *, now: datetime, station_name: str | None, extras: bool = False) -> dict:
    """“气象实测结构”本身，不查“看天气”权限：调用方须已核对能读这个基地
    （公司侧 read 先过 weather.target；公司大屏在已核对本基地单元的大屏事务里直接调）。
    extras：连同 EXTRA_ITEMS 一起取，只有公司自己看时用。"""
    source = tx.one(
        "SELECT observed_point_ids FROM farm.alert_weather_sources "
        "WHERE organization_id=%s AND station_id=%s",
        (tx.org, station_id),
    )
    if not source or not source.get("observed_point_ids"):
        return {"configured": False, "station_name": station_name, "items": []}
    rain = station_rows(tx, station_id, now, WINDOW, [RAIN_CODE])
    wanted = (*ITEMS, *EXTRA_ITEMS) if extras else ITEMS
    codes = [code for _, code in wanted if code != RAIN_CODE]
    others = station_rows(tx, station_id, now, OFFLINE_AFTER, codes)
    items = summarize([*rain, *others], now=now, rain_truncated=len(rain) >= ROW_CAP)
    return {"configured": True, "station_name": station_name, "items": items}


# 走势图（公司大屏地块画面点气象格子，2026-12-19）：按时间分段，每段一个点。
TREND_MAX = timedelta(days=7)
# 一次最多取一天：气象站 30 秒一条，一天约 2880 条，在 ROW_CAP 以内
TREND_CHUNK = timedelta(days=1)
# 雨量第一段要有个起点读数，往前多取一点
TREND_RAIN_LEAD = timedelta(minutes=30)


# 走势图只用到这些字段（_accepted / accept_weather）：缓存前裁掉其余，每行从约 5KB 降到几百字节
_TREND_FROZEN_KEYS = (
    "metric_code", "unit", "point_id", "value", "quality", "calibration_state", "source_type",
    "test_only", "data_truth", "station_data_truth_at_ingest", "station_source_type_at_ingest",
    "registry_status",
)


def _trend_row(row: dict) -> dict:
    frozen, proof = row.get("frozen"), row.get("provenance")
    if isinstance(frozen, dict):
        frozen = {k: frozen[k] for k in _TREND_FROZEN_KEYS if k in frozen}
    if isinstance(proof, dict):
        proof = {"resolution_state": proof.get("resolution_state")}
    return {"event_id": row.get("event_id"), "observed_at_ms": row.get("observed_at_ms"),
            "frozen": frozen, "provenance": proof}


def trend_rows(tx, station_id, code: int, start: datetime, end: datetime) -> list[dict]:
    """[start, end) 这个基地气象站某一指标的原始读数，按天分次取；
    某一天正好取满 ROW_CAP 说明可能被截断，报错不画。
    窗口超过 1 小时经 weather_rows_cache 分段缓存（走势图单独一份、不截行数），口径同 station_rows。"""
    since_ms, until_ms = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
    chunk_ms = int(TREND_CHUNK.total_seconds() * 1000)

    def fetch(a: int, b: int) -> list[dict]:
        rows: list[dict] = []
        at = a
        while at < b:
            until = min(at + chunk_ms, b)
            chunk = tx.all(
                "SELECT * FROM farm.station_weather_rows(%s,%s,%s,%s::integer[]) "
                "ORDER BY observed_at_ms,event_id",
                (station_id, at, until, [code]),
            )
            if len(chunk) >= ROW_CAP:
                raise TrendTooLarge()
            rows.extend(_trend_row(row) for row in chunk)
            at = until
        return rows

    if not weather_rows_cache.wanted(since_ms, until_ms):
        return fetch(since_ms, until_ms)
    key = _cache_key(tx, station_id, [code], "trend")
    rows = weather_rows_cache.rows(key, since_ms, until_ms, fetch, capped=False)
    # 缓存按小时取，“某一天满上限”要在这里按原来的分天数一遍（从 start 起每 TREND_CHUNK 一天）
    per_day = Counter((int(row["observed_at_ms"]) - since_ms) // chunk_ms for row in rows)
    if per_day and max(per_day.values()) >= ROW_CAP:
        weather_rows_cache.drop(key)
        raise TrendTooLarge()
    return rows


class TrendTooLarge(Exception):
    """某一天的读数取满了上限，可能不完整。"""


def trend(rows: Iterable[dict], name: str, start: datetime, end: datetime, buckets: int) -> list[dict]:
    """把 [start, end) 分成 buckets 段，每段一个点：{observed_at, value}。
    雨量画这一段下的雨（累计读数的差，RainCounter 口径），时刻取这段最后一条读数；
    其余各项取这一段最后一条合格读数。几个测点时只用读数最多的那个（同近 24 小时雨量）。没有读数的段不出点。"""
    points: dict[str, list[tuple[datetime, Decimal]]] = defaultdict(list)
    lead = start - TREND_RAIN_LEAD if name == "rain_24h" else start
    for item, point, at, value in _accepted(list(rows), lead, end):
        if item == name and at < end:
            points[point].append((at, value))
    if not points:
        return []
    readings = sorted(max(points.values(), key=len), key=lambda r: r[0])
    size = (end - start) / buckets
    grouped: dict[int, list[tuple[datetime, Decimal]]] = defaultdict(list)
    before: tuple[datetime, Decimal] | None = None
    for at, value in readings:
        if at < start:
            before = (at, value)
            continue
        grouped[min(buckets - 1, int((at - start) / size))].append((at, value))
    result = []
    if name != "rain_24h":
        for index in sorted(grouped):
            last_at, last_value = grouped[index][-1]
            result.append({"observed_at": _iso(last_at), "value": _num(last_value)})
        return result
    # 雨量：整个窗口只用一个计数器（判错的读数不会成为下一段的起点），
    # 每段的雨 = 段末累计 - 段首累计；中断后补上的雨记在读数恢复的那一段。
    counter = RainCounter()
    fed = False
    if before is not None:
        counter.add(*before)
        fed = True
    total = counter.finish().total
    for index in sorted(grouped):
        segment = grouped[index]
        for at, value in segment:
            counter.add(at, value)
        after = counter.finish().total
        if fed or len(segment) > 1:  # 只有一条读数又没有起点，算不出这一段下了多少
            mm = max(after - total, Decimal(0)).quantize(_ONE_DECIMAL, rounding=ROUND_HALF_UP)
            result.append({"observed_at": _iso(segment[-1][0]), "value": _num(mm)})
        total, fed = after, True
    return result
