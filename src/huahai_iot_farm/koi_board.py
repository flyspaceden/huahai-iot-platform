"""锦鲤通道：鱼池列表与鱼池看板（18 项指标评级、停更与异常处理、提示）。

- build_items / build_notices：纯函数，给看板、指标详情（Task 7）、每日摘要（Task 8）共用；
- probe_series / parse_rows / to_ms：某一路探头的分段序列，看板的 24 小时序列与指标详情的曲线共用；
- pools / board：两条只读接口，先判公司类型（非锦鲤 409 KOI_ONLY），再核“看读数”，再核塘范围；
- 最新读数取 farm.overview_iot（与首页、提醒设置同一来源），过去 24 小时序列取 farm.koi_unit_telemetry
  （迁移 next/045，结果与 GET …/units/{unit_id}/iot/series 的 farm.iot_unit_telemetry 相同，只是取数更快），
  都在本事务内执行，读数函数出错只当没有数据，不让看板报错；
- 看板的 summary 读 farm.koi_daily_summaries 当天（上海日期）的一条（由 koi-routine 例行任务生成）。
"""

from __future__ import annotations

import logging
import math
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg

from huahai_iot.metrics import get_metric

from . import koi_disease_risk, koi_manual, probe_history
from .koi_derived import swing, unionized_ammonia
from .koi_indicators import GROUP_TITLES, INDICATORS, RANGES_VERSION, rate
from .repository import fail

log = logging.getLogger(__name__)

READ = "iot.telemetry.read"
SUBMIT = "koi.water.submit"
CONFIGURE = "iot.alerts.configure"
POND = "POND"

STATE_TEXTS = {
    "OK": "",
    "STALE": "数据已停更",
    "ABNORMAL": "读数异常",
    "NOT_CONNECTED": "未接入",
    "NOT_MEASURED": "还没测",
}
TOO_SHORT = "数据不足 12 小时"
STALE_FLOOR_SECONDS = 1800
DEFAULT_DISPLAY_SECONDS = 600
# 非离子氨的三项原始指标，缺少时按这个顺序列名
NH3_INPUTS = ("tan", "ph", "temp")
# 日变化指标 → 用哪个原始指标的 24 小时序列
SWINGS = {"temp_swing": "temp", "ph_swing": "ph"}
MIN_COVERAGE = timedelta(hours=12)
SERIES_BUCKETS = 288  # 24 小时按 5 分钟一段
LOW_TEMP = 12
NOTICE_TEXTS = {
    "ph_swing": "pH 一天内波动 {v}，偏大。通常是碱度（KH）偏低，建议测一次 KH。",
    "temp_swing": "水温一天内变化 {v}℃，偏大，注意保温或遮阳。",
    "nh3": "非离子氨 {v} mg/L，偏高，建议减少投喂并换水。",
    "kh": "KH {v} mg/L，偏离建议范围，pH 可能不稳。",
    "gh": "GH {v} mg/L，偏离建议范围。",
    "chlorine": "检出余氯，请立即除氯。",
}
LOW_TEMP_TEXT = "低温期，少喂或停喂。"
# 探头来源切换：同一路探头的时间范围里既有“显式测点绑定”又有“采集登记”的读数时，读数函数报
# SCREEN_SOURCE_IDENTITY_REQUIRED（两种来源的身份不同，不能拼成一条曲线）。这时曲线取不到，给出提示；
# 锦鲤公司的盒子与探头一律走采集登记接入（见 docs/DEPLOYMENT.md 10.22），正常不会遇到。
SOURCE_SWITCHING = "SCREEN_SOURCE_IDENTITY_REQUIRED"
SOURCE_SWITCHING_NOTICE = {
    "key": "source_switching", "level": "INFO", "text": "探头来源切换中，部分曲线暂不可用"
}
SOURCE_SWITCHING_SERIES_TEXT = "探头来源切换中，这段时间的曲线暂不可用"
PROBE_CODES = [item.metric_code for item in INDICATORS.values() if item.metric_code is not None]
# farm.overview_iot 一次最多查 12 个指标码；超过会让整次查询失败、看板全部探头格子变成“未接入”
OVERVIEW_IOT_MAX_CODES = 12
assert len(PROBE_CODES) <= OVERVIEW_IOT_MAX_CODES, "锦鲤探头指标超过 overview_iot 一次能查的 12 个"
CHANNEL_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")


# ---------------------------------------------------------------- 纯函数

def _number_text(value: float) -> str:
    """最多 3 位小数、去掉末尾的 0：6.8 → "6.8"，1.0 → "1"，0.15207 → "0.152"。"""
    text = f"{round(value, 3):f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _sane(item, value) -> bool:
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        return False
    return item.sane_min <= value <= item.sane_max


def _when(value):
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _latest(readings):
    """同一指标多路探头：取采样时间最新的一路（采样时间缺失的排最后）。"""
    floor = datetime.min.replace(tzinfo=UTC)
    return max(readings, key=lambda r: _when(r.get("observed_at")) or floor)


def _stale(reading) -> bool:
    display = reading.get("display_seconds") or DEFAULT_DISPLAY_SECONDS
    freshness = reading.get("freshness_seconds")
    return freshness is None or freshness > max(3 * display, STALE_FLOOR_SECONDS)


def _item(item, state, *, value=None, source=None, observed_at=None, channel=None, state_text=None):
    ok = state == "OK"
    return {
        "key": item.key,
        "name": item.name,
        "unit": item.unit,
        "group": item.group,
        "kind": item.kind,
        "state": state,
        "state_text": STATE_TEXTS.get(state, "") if state_text is None else state_text,
        # 只有正常读数才评级；电导率、TDS 不评级（level 恒为 None）
        "level": rate(item.key, value) if ok and value is not None else None,
        # NaN / 无穷大（读数解析不了或质量不合格）不能进 JSON，按无数值返回
        "value": value if value is not None and math.isfinite(value) else None,
        "value_text": _number_text(value) if value is not None and math.isfinite(value) else None,
        "source": source,
        "observed_at": observed_at,
        "manual_allowed": item.manual_allowed,
        "channel": channel,
    }


def _measured(item, probe, manual):
    """探头指标与手工指标：探头优先，没有探头读数时用手工数。"""
    readings = (probe.get(item.metric_code) or []) if item.metric_code is not None else []
    if readings:
        r = _latest(readings)
        value = r.get("value")
        value = float(value) if isinstance(value, (int, float)) else math.nan
        channel = {"gateway_id": r.get("gateway_id"), "channel_id": r.get("channel_id")}
        state = "STALE" if _stale(r) else "OK" if _sane(item, value) else "ABNORMAL"
        return _item(
            item, state, value=value, source="PROBE", observed_at=r.get("observed_at"), channel=channel
        )
    entry = manual.get(item.key) if item.manual_allowed else None
    if entry is not None:
        value = float(entry["value"])
        state = "OK" if _sane(item, value) else "ABNORMAL"
        return _item(item, state, value=value, source="MANUAL", observed_at=entry.get("measured_at"))
    return _item(item, "NOT_MEASURED" if item.kind == "MANUAL" else "NOT_CONNECTED")


def _nh3(item, measured):
    """非离子氨：氨氮、pH、水温都要是探头来源且读数正常才算。"""
    missing = [
        INDICATORS[key].name
        for key in NH3_INPUTS
        if not (measured[key]["state"] == "OK" and measured[key]["source"] == "PROBE")
    ]
    if missing:
        return _item(item, "MISSING_INPUT", source="DERIVED", state_text=f"缺少{'、'.join(missing)}数据")
    tan, ph, temp = (measured[key]["value"] for key in NH3_INPUTS)
    observed = [_when(measured[key]["observed_at"]) for key in NH3_INPUTS]
    value = round(unionized_ammonia(tan, ph, temp), 4)
    observed_at = min((o for o in observed if o), default=None)
    return _item(item, "OK", value=value, source="DERIVED", observed_at=observed_at)


def _swing(item, series, now):
    """日变化：序列里超出合理范围的点先剔除，剩余不足 2 个点按数据不足（覆盖不足 12 小时由取数时判定）。"""
    base = INDICATORS[SWINGS[item.key]]
    points = [float(v) for v in series or [] if _sane(base, v)]
    value = swing(points)
    if value is None:
        return _item(item, "MISSING_INPUT", source="DERIVED", state_text=TOO_SHORT)
    return _item(item, "OK", value=round(value, 4), source="DERIVED", observed_at=now)


def build_items(
    probe: dict[int, list[dict]], manual: dict[str, dict], day_series: dict[str, list[float]], now
) -> list[dict]:
    """18 项指标按目录顺序各一项。

    probe[metric_code]：该指标各路探头的最新读数 [{value, observed_at, freshness_seconds, display_seconds,
    gateway_id, channel_id}]；manual[indicator]：最近一条未作废的手工数 {value, measured_at}；
    day_series["temp" | "ph"]：过去 24 小时的数值序列（调用方只在覆盖满 12 小时时给）。
    """
    measured = {
        key: _measured(item, probe, manual) for key, item in INDICATORS.items() if item.kind != "DERIVED"
    }
    result = []
    for key, item in INDICATORS.items():
        if key == "nh3":
            result.append(_nh3(item, measured))
        elif key in SWINGS:
            result.append(_swing(item, day_series.get(SWINGS[key]), now))
        else:
            result.append(measured[key])
    return result


def build_notices(items: list[dict]) -> list[dict]:
    """提示：算出来的和手工的指标处于注意 / 危险时各一句；水温正常且低于 12℃ 加一句越冬提示（不算故障）。"""
    notices = []
    for item in items:
        if item["state"] != "OK":
            continue
        if item["key"] == "temp" and item["value"] < LOW_TEMP:
            notices.append({"key": "temp", "level": item["level"], "text": LOW_TEMP_TEXT})
        template = NOTICE_TEXTS.get(item["key"])
        if template and item["level"] in ("WARN", "DANGER"):
            text = template.format(v=item["value_text"])
            notices.append({"key": item["key"], "level": item["level"], "text": text})
    return notices


def counts(items: list[dict]) -> tuple[int, int]:
    """(注意项数, 危险项数)。"""
    levels = [item["level"] for item in items]
    return levels.count("WARN"), levels.count("DANGER")


# ---------------------------------------------------------------- 取数

def _reason(error) -> str | None:
    """读数函数抛出的 HUAI_REASON:XXX → XXX（不是这种报错为 None）。"""
    message = getattr(getattr(error, "diag", None), "message_primary", None) or ""
    return message.removeprefix("HUAI_REASON:") if message.startswith("HUAI_REASON:") else None


def source_switching(tx) -> bool:
    """本事务里是否有哪一路曲线因探头来源切换（SCREEN_SOURCE_IDENTITY_REQUIRED）取不到。"""
    return bool(getattr(tx, "_koi_source_switching", False))


def clear_source_switching(tx) -> None:
    """清掉本事务上的来源切换标记（例行任务一个事务里逐塘处理时，每口塘开始前清一次）。"""
    tx._koi_source_switching = False


def _guarded(tx, label, query, context=None):
    """读数函数出错只当没有数据（与提醒设置一致）；串行化冲突 / 死锁照常抛出给外层重试。

    来源切换（SCREEN_SOURCE_IDENTITY_REQUIRED）另记原因与 context（塘、指标、时间范围），
    并在本事务上做标记，供看板 / 指标详情给出提示；其他错误行为不变。
    """
    try:
        with tx.connection.transaction():
            return query()
    except (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected):
        raise
    except psycopg.Error as error:
        reason = _reason(error)
        if reason == SOURCE_SWITCHING:
            tx._koi_source_switching = True
            log.warning("koi board: %s query failed reason_code=%s %s", label, reason,
                        " ".join(f"{k}={v}" for k, v in (context or {}).items()))
        else:
            log.warning("koi board: %s query failed (%s)", label, type(error).__name__)
        return None


def _float(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return math.nan


def _probe_readings(tx, unit_ids, now, *, strict: bool = False) -> dict[str, dict[int, list[dict]]]:
    """{unit_id: {metric_code: [读数]}}：每路探头的最新读数。

    strict=True（月度报告用）：查询出错直接抛出，不当成没有探头；默认照旧出错只当没有数据。
    """
    if not unit_ids:
        return {}

    def query():
        return tx.one(
            "SELECT farm.overview_iot(%s::uuid[], '{}'::uuid[], %s::int[]) AS facts",
            ([str(u) for u in unit_ids], PROBE_CODES),
        )["facts"]

    facts = query() if strict else _guarded(tx, "latest", query)
    grouped: dict[str, dict[int, list[dict]]] = {}
    for r in (facts or {}).get("readings") or []:
        # 只看设备读数（与提醒设置一致）；没有采样时间的空读数不算数据
        if r.get("source_type") not in (None, "DEVICE") or r.get("metric_code") not in PROBE_CODES:
            continue
        observed = _when(r.get("observed_at"))
        if observed is None:
            continue
        definition = get_metric(r["metric_code"])
        display = definition.display_interval_seconds if definition else None
        # 质量不合格的读数按读数异常显示
        value = _float(r.get("value_text")) if r.get("quality") in (None, "GOOD") else math.nan
        grouped.setdefault(str(r.get("unit_id")), {}).setdefault(r["metric_code"], []).append({
            "value": value,
            "observed_at": observed,
            "freshness_seconds": max(0, int((now - observed).total_seconds())),
            "display_seconds": display or DEFAULT_DISPLAY_SECONDS,
            "gateway_id": r.get("gateway_id"),
            "channel_id": r.get("channel_id"),
        })
    return grouped


def _valid_channel(gateway_id, channel_id) -> bool:
    try:
        UUID(str(gateway_id))
    except ValueError:
        return False
    return isinstance(channel_id, str) and CHANNEL_PATTERN.fullmatch(channel_id) is not None


EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def to_ms(moment: datetime) -> int:
    """时间点 → 毫秒时间戳（farm.koi_unit_telemetry 的时间参数）。"""
    return (moment - EPOCH) // timedelta(milliseconds=1)


def parse_rows(item, rows) -> list[tuple[datetime, float]]:
    """farm.koi_unit_telemetry 返回的行 → [(采样时间, 数值)]，按时间正序。

    质量不合格、数值解析不了、超出合理范围、没有采样时间的点都剔除。
    """
    points = []
    for row in rows or []:
        original = row.get("original") or {}
        if original.get("quality") not in (None, "GOOD"):
            continue
        value, observed = _float(original.get("value_text")), _when(row.get("observed_at"))
        if observed is not None and _sane(item, value):
            points.append((observed, value))
    return sorted(points)


def _telemetry_rows(tx, unit_id, code, since_ms, until_ms, gateway_id, channel_id, buckets):
    """某一路探头在 [since_ms, until_ms] 内的分段序列（每段取最新一个读数）；查询出错返回 None。

    走迁移 next/045 的 farm.koi_unit_telemetry：结果与 farm.iot_unit_telemetry(…, false, …) 相同，
    只按这一路的索引取数、按时间段判断来源，30 天真实密度不再超时。换过盒子的探头前后接成一条。
    """
    return _guarded(
        tx,
        "series",
        lambda: probe_history.unit_rows(
            tx, unit_id, code, since_ms, until_ms, gateway_id, channel_id, buckets
        ),
        {"unit_id": unit_id, "metric_code": code, "since_ms": since_ms, "until_ms": until_ms},
    )


def probe_rows(tx, unit_id, key, probe, since_ms, until_ms, buckets) -> list[dict] | None:
    """某探头指标（取最新那一路探头）的分段原始行；没有探头或通道标识不合法时为空，查询出错为 None。"""
    item = INDICATORS[key]
    readings = (probe.get(item.metric_code) or []) if item.metric_code is not None else []
    if not readings:
        return []
    latest = _latest(readings)
    if not _valid_channel(latest["gateway_id"], latest["channel_id"]):
        return []
    return _telemetry_rows(
        tx, unit_id, item.metric_code, since_ms, until_ms, latest["gateway_id"], latest["channel_id"], buckets
    )


def probe_series(tx, unit_id, key, probe, since_ms, until_ms, buckets) -> list[tuple[datetime, float]]:
    """某探头指标（取最新那一路探头）的分段序列；没有探头或通道标识不合法时为空。"""
    return parse_rows(INDICATORS[key], probe_rows(tx, unit_id, key, probe, since_ms, until_ms, buckets))


def _day_series(tx, unit_id, probe, now) -> dict[str, list[float]]:
    """水温、pH 过去 24 小时的序列（取最新那一路探头），剔除不合理的点后覆盖不足 12 小时的不给。"""
    until = to_ms(now)
    since = until - 24 * 3600 * 1000
    series = {}
    for key in set(SWINGS.values()):
        points = probe_series(tx, unit_id, key, probe, since, until, SERIES_BUCKETS)
        if points and points[-1][0] - points[0][0] >= MIN_COVERAGE:
            series[key] = [value for _, value in points]
    return series


def unit_items(tx, unit_id, now=None, probe=None, *, with_swings=True) -> list[dict]:
    """某口鱼池的 18 项指标（调用方自己先核公司类型、权限与范围）。

    with_swings=False 时不取水温 / pH 的 24 小时序列（省两次 farm.koi_unit_telemetry），
    两项日变化按数据不足返回、不评级——只给不需要日变化的调用方用（如指标详情的非日变化指标）。
    """
    now = now or datetime.now(UTC)
    if probe is None:
        probe = _probe_readings(tx, [unit_id], now).get(str(unit_id), {})
    day_series = _day_series(tx, unit_id, probe, now) if with_swings else {}
    return build_items(probe, koi_manual.latest(tx, unit_id), day_series, now)


_DIGITS = "零一二三四五六七八九"
# “二组”“十二号塘”先换成“2组”“12号塘”，中文数字也按大小排
_SPELLED = re.compile(r"([一二三四五六七八九]?)十([一二三四五六七八九]?)(?=[组号塘池棚区队班期场排栋舍园片块])"
                      r"|([一二三四五六七八九])(?=[组号塘池棚区队班期场排栋舍园片块])")


def _spelled(found: re.Match) -> str:
    tens, ones, single = found.groups(default="")
    return str(_DIGITS.index(single) if single else (_DIGITS.index(tens) if tens else 1) * 10 + (_DIGITS.index(ones) if ones else 0))


def _natural_key(name: str | None) -> list:
    """按名字里的数字自然排序：1号 < 2号 < 10号（数字段按数值比，其余按字符串比）。"""
    # re.split 带分组：奇数位是数字段，偶数位是其余文字（不用 isdigit，免得“²”之类被当成数字）
    return [int(part) if i % 2 else part for i, part in enumerate(re.split(r"(\d+)", _SPELLED.sub(_spelled, name or "")))]


# ---------------------------------------------------------------- 接口

def pools(tx, now=None):
    """当前用户有权看的全部鱼池，各带注意 / 危险项数。"""
    from .overview import visible_units

    koi_manual.require_koi(tx)
    tx.require(READ)
    now = now or datetime.now(UTC)
    # 鱼池就是现有的“塘”（unit_type='POND'），其他生产单元不列
    ponds = [u for u in visible_units(tx) if u["unit_type"] == POND]
    units = sorted(ponds, key=lambda u: (_natural_key(u["name"]), u["name"] or "", str(u["unit_id"])))
    # 列表只取最新读数（一次 overview_iot）和最近的手工数（一次查询），不取 24 小时序列：
    # 逐塘取序列会让耗时随塘数线性增长（20 口塘 40 多秒）。日变化两项因此不计入列表的注意 / 危险项数。
    unit_ids = [u["unit_id"] for u in units]
    probe = _probe_readings(tx, unit_ids, now)
    manual = koi_manual.latest_many(tx, unit_ids)
    result = []
    for unit in units:
        key = str(unit["unit_id"])
        items = build_items(probe.get(key, {}), manual.get(key, {}), {}, now)
        warn, danger = counts([i for i in items if i["key"] not in SWINGS])
        result.append({
            "unit_id": unit["unit_id"],
            "name": unit["name"],
            "station_id": unit["station_id"],
            "warn_count": warn,
            "danger_count": danger,
        })
    return {"ranges_version": RANGES_VERSION, "items": result}


def board(tx, unit_id, now=None):
    """一口鱼池的看板：四组共 18 项、提示、当天的每日摘要（还没生成为 null）。"""
    from .koi_summary import summary_for  # 摘要模块依赖本模块的取数函数，这里延迟导入

    koi_manual.require_koi(tx)
    tx.require(READ)
    unit = tx.resource("unit", unit_id)
    if unit["unit_type"] != POND:
        # 不是塘的生产单元不算鱼池：与不存在一样回 404
        fail()
    now = now or datetime.now(UTC)
    items = unit_items(tx, unit_id, now)
    permissions = tx.permissions()
    return {
        "unit": {"unit_id": unit["unit_id"], "name": unit["name"]},
        "ranges_version": RANGES_VERSION,
        "summary": summary_for(tx, unit_id, now),
        "notices": build_notices(items) + ([dict(SOURCE_SWITCHING_NOTICE)] if source_switching(tx) else []),
        "groups": [
            {"key": key, "title": title, "items": [i for i in items if i["group"] == key]}
            for key, title in GROUP_TITLES.items()
        ],
        "can_submit_manual": SUBMIT in permissions,
        "can_configure_alert": CONFIGURE in permissions,
        # 病害风险提示（环境线索，不是诊断）；资料读不到时为 null，看板其他内容照常
        "disease_risks": koi_disease_risk.for_items(items, now),
    }
