"""地块土壤预警的国家标准默认线（四期“数据约定 C1”）。

只对地块（unit_type='FIELD'）：评价时临时合进提醒项，不写进 farm.alert_items。
- 41302 土壤湿度：地块档案填了土壤质地和田间持水量才有；
  预警线 = 田间持水量 ×（50 + 质地加减）%（中旱），严重线 = 田间持水量 ×（40 + 质地加减）%（重旱），
  保留两位小数（GB/T 32136-2015，探头是体积含水率，写“参照”）。
- 41304 土壤 pH：所有地块都有；低于 4.5 / 高于 9.0 报预警，没有严重线（HJ 964-2018 附录 D，写“参照”）。
- 持续 60 分钟；开始盯的时间取单元建立时间，地块档案改过就取档案的更新时间（取较晚的）。
公司在 farm.alert_items 里有同一单元同一指标的行（不论开没开）就以那一行为准（merge），停用就是不报。
线和标准编号只在 ai_report_standards 一处。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from . import ai_report_standards as std

# 地块可选的土壤四项（名字和单位取平台指标目录，不在这里写）
SOIL_METRICS = (
    std.METRICS["soil_temp"],
    std.METRICS["soil_humidity"],
    std.METRICS["soil_ec"],
    std.METRICS["soil_ph"],
)
HUMIDITY = std.METRICS["soil_humidity"]
PH = std.METRICS["soil_ph"]
DEFAULT_METRICS = (HUMIDITY, PH)  # default_items 会给默认线的指标；评价器按基地取读数时照它带上
CUSTOM_PREFIX = "自设线："
_CENT = Decimal("0.01")


def _standard(key):
    return std.STANDARDS[key][0]


def _later(*values):
    found = [v for v in values if v is not None]
    return max(found) if found else None


def _virtual(unit, code, watched_since, reference, **lines):
    """与 farm.alert_items 一行同样的键，另加 source / standard_suffix。"""
    return {
        "item_id": None,
        "organization_id": unit.get("organization_id"),
        "unit_id": unit.get("unit_id"),
        "metric_code": code,
        "enabled": True,
        "warn_low": None,
        "warn_high": None,
        "crit_low": None,
        "crit_high": None,
        **lines,
        "sustain_minutes": std.SOIL_ALERT_SUSTAIN_MINUTES,
        "version": 0,
        "updated_by": None,
        "created_at": watched_since,
        "updated_at": watched_since,
        "source": "STANDARD",
        "standard_suffix": "参照 " + _standard(reference),
    }


def drought_relative(profile):
    """(预警线, 严重线) 的土壤相对湿度（%，已按质地加减）；档案没填质地或田间持水量时返回 None。"""
    profile = profile or {}
    texture = profile.get("soil_texture")
    if texture not in std.DROUGHT_SHIFT or profile.get("field_capacity_pct") is None:
        return None
    shift = std.DROUGHT_SHIFT[texture]
    return tuple(Decimal(line) + shift for line in std.SOIL_ALERT_DROUGHT)


def default_items(unit: dict, profile: dict | None) -> dict[int, dict]:
    """{metric_code: 虚拟提醒项}（见模块说明）。"""
    watched_since = _later(unit.get("created_at"), (profile or {}).get("updated_at"))
    items = {}
    relative = drought_relative(profile)
    if relative is not None:
        capacity = Decimal(str(profile["field_capacity_pct"]))
        warn, crit = ((capacity * r / 100).quantize(_CENT, rounding=ROUND_HALF_UP) for r in relative)
        items[HUMIDITY] = {
            **_virtual(unit, HUMIDITY, watched_since, "DROUGHT", warn_low=warn, crit_low=crit),
            "standard_relative": relative,
        }
    low, high = std.SOIL_ALERT_PH
    items[PH] = _virtual(unit, PH, watched_since, "SOIL_PH", warn_low=low, warn_high=high)
    return items


def merge(configured: dict[int, dict], defaults: dict[int, dict]) -> dict[int, dict]:
    """自设行（不论开没开）覆盖默认项；自设行带 source='CUSTOM'。"""
    merged = dict(defaults)
    for code, row in configured.items():
        merged[code] = {**row, "source": "CUSTOM"}
    return merged


def _ph_grade(side):
    acid, alkali = std.SOIL_PH_BANDS[0][1], std.SOIL_PH_BANDS[-1][1]
    return {"LOW": acid, "HIGH": alkali}.get(side, acid + "或" + alkali)


def suffix(item, level, side):
    """国标默认项说明文字的后缀，如“（中旱，参照 GB/T 32136-2015）”。side：越线方向 LOW / HIGH / None。"""
    if item["metric_code"] == HUMIDITY:
        grade = std.DROUGHT_LEVELS[2] if level == "CRITICAL" else std.DROUGHT_LEVELS[1]  # 重旱 / 中旱
    else:
        grade = _ph_grade(side)
    return f"（{grade}，{item.get('standard_suffix') or ''}）"


def decorate(item, level, text, side):
    """按项的来源加前后缀：自设线前面加“自设线：”，国标线后面加等级和标准号；塘口的项（没有 source）原样。"""
    source = item.get("source")
    if source == "CUSTOM":
        return CUSTOM_PREFIX + text
    if source == "STANDARD":
        return text + suffix(item, level, side)
    return text


def _plain(number):
    return format(Decimal(number).normalize(), "f")


def standard_text(item) -> str:
    """设置页上国标默认项的说明。"""
    if item["metric_code"] == HUMIDITY:
        warn, crit = item["standard_relative"]
        return (
            f"土壤湿度低于田间持水量的 {_plain(warn)}%（{std.DROUGHT_LEVELS[1]}）报预警，"
            f"低于 {_plain(crit)}%（{std.DROUGHT_LEVELS[2]}）报严重，参照 {_standard('DROUGHT')}"
        )
    low, high = std.SOIL_ALERT_PH
    return (
        f"土壤 pH 低于 {_plain(low)}（{_ph_grade('LOW')}）或高于 {_plain(high)}"
        f"（{_ph_grade('HIGH')}）报预警，参照 {_standard('SOIL_PH')}"
    )
