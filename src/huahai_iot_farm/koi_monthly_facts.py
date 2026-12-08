"""锦鲤月度报告：拼快照（约定 B）、概况数字、结论句、“本月无数据”判断。

纯函数，不连库：fish = koi_monthly_fish.build(...) 的返回，water = koi_monthly_water.read(...) 的返回。
结论句由程序按固定句式写，不调大模型，不写药名。
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .koi_indicators import RANGES_VERSION
from .koi_scores import BAND_LABEL

LOCAL = ZoneInfo("Asia/Shanghai")
MAX_LINES = 5


def month_bounds(month: date) -> tuple[datetime, datetime, list[date]]:
    """北京时间 [当月 1 日 00:00, 次月 1 日 00:00) 和当月每一天。"""
    first = month.replace(day=1)
    following = (first + timedelta(days=32)).replace(day=1)
    days = [first + timedelta(days=i) for i in range((following - first).days)]
    return datetime.combine(first, time(), LOCAL), datetime.combine(following, time(), LOCAL), days


def _bad_days(indicator: dict) -> int:
    bands = indicator.get("band_days")
    if bands is None:
        return 0
    return (bands.get("WARN") or 0) + (bands.get("DANGER") or 0)


def _has_data(indicator: dict) -> bool:
    return bool(indicator.get("data_days"))


def _water_line(ponds: list[dict]) -> str | None:
    worst = None  # (天数, 池名, 指标名)，同天数取先出现的
    for pond in ponds:
        for indicator in pond["indicators"]:
            n = _bad_days(indicator)
            if n > 0 and (worst is None or n > worst[0]):
                worst = (n, pond["name"], indicator["name"])
    if worst is not None:
        n, pond_name, indicator_name = worst
        return f"本月 {len(ponds)} 口池中，{pond_name}的{indicator_name}有 {n} 天进入“注意”或“危险”。"
    # 只有不评级的指标（电导率、TDS）有数据时，说不上“都在优秀或正常”
    if any(_has_data(i) and i.get("band_days") is not None for p in ponds for i in p["indicators"]):
        return "本月各池水质日均值都在“优秀”或“正常”。"
    return None


def _alert_line(alerts: dict) -> str:
    if not alerts["total"] or not alerts["rows"]:
        return "本月没有预警。"
    top = max(alerts["rows"], key=lambda r: r["count"])  # 同次数取先出现的
    return f"本月共 {alerts['total']} 次预警，最多的是{top['pond']}的{top['metric']}（{top['count']} 次）。"


def _lines(fish: dict, water: dict) -> list[str]:
    stock, growth, scores = fish["stock"], fish["growth"], fish["scores"]
    lines = []
    if (line := _water_line(water["ponds"])) is not None:
        lines.append(line)
    lines.append(_alert_line(water["alerts"]))
    lines.append(
        f"月底在养 {stock['closing']} 条，本月新建档 {stock['created']} 条、卖出 {stock['sold']} 条、"
        f"淘汰 {stock['culled']} 条、死亡 {stock['dead']} 条。"
    )
    if growth["comparable"] and growth["mean"] is not None:
        lines.append(f"本月 {growth['comparable']} 条鱼有可比体长，平均长了 {growth['mean']:.1f} 厘米。")
    if scores["scored"]:
        top = scores["bands"].get("TOP10") or 0
        line = f"本月 {scores['scored']} 条鱼有评分"
        if top:  # 没有一条在前 10% 档时不写“其中 0 条”
            line += f"，其中 {top} 条在“{BAND_LABEL['TOP10']} 档”"
        lines.append(line + "。")
    return lines[:MAX_LINES]


def assemble(month: date, fish: dict, water: dict) -> dict:
    """约定 B 的整个 payload。"""
    _, _, days = month_bounds(month)
    stock = fish["stock"]
    overview = {
        "ponds": len(water["ponds"]),
        "keeping": stock["closing"],
        "created": stock["created"],
        "sold": stock["sold"],
        "culled": stock["culled"],
        "dead": stock["dead"],
        "alerts": water["alerts"]["total"],
        "completeness": water["completeness"],
        "lines": _lines(fish, water),
    }
    return {
        "month": days[0].strftime("%Y-%m"),
        "days": [d.isoformat() for d in days],
        "ranges_version": RANGES_VERSION,
        "overview": overview,
        "ponds": water["ponds"],
        "alerts": water["alerts"],
        "risks": water["risks"],
        "stock": stock,
        "growth": fish["growth"],
        "scores": fish["scores"],
        "media": fish["media"],
        "appendix": fish["appendix"],
    }


def is_empty(payload: dict) -> bool:
    """设计稿 §6.5：各池无指标数据、无预警，鱼群无变动/换池，无照片视频、评分、参赛。"""
    stock, media = payload["stock"], payload["media"]
    return (
        not payload["alerts"]["total"]
        and not any(_has_data(i) for p in payload["ponds"] for i in p["indicators"])
        and not stock["changes"]
        and not stock["moves"]
        and media["photos"] == 0
        and media["videos"] == 0
        and payload["scores"]["scored"] == 0
        and not media["shows"]
    )
