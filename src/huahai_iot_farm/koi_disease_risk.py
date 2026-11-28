"""锦鲤病害风险提示：拿鱼池看板已算好的指标对照资料文件里的风险规则，给出环境线索（不是诊断）。

规则见 docs/plans/KOI_DISEASE_KNOWLEDGE_DESIGN_20261128.md 第 8 节。
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

log = logging.getLogger(__name__)

NOTE = "根据水质条件给出的环境线索，不是诊断，也不代表鱼已发病。"
MANUAL_MAX_AGE = timedelta(hours=24)
LEVEL_TEXTS = {"WARN": "注意", "DANGER": "危险"}


def _when(value):
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _counts(item, now) -> bool:
    """这项指标能不能作为“需留意”的理由：正常读数、注意或危险；手工填的还要 24 小时内。"""
    if item.get("state") != "OK" or item.get("level") not in LEVEL_TEXTS:
        return False
    if item.get("source") == "MANUAL":
        observed = _when(item.get("observed_at"))
        return observed is not None and now - observed <= MANUAL_MAX_AGE
    return True


def _in_window(value, window) -> bool:
    low, high = window.get("min"), window.get("max")
    return (low is None or value >= low) and (high is None or value <= high)


def evaluate(
    items: list[dict], rules: list[dict], names: dict[str, str], version: str, now: datetime
) -> dict:
    by_key = {item["key"]: item for item in items}
    temp = by_key.get("temp")
    result = {"version": version, "watch": [], "season": [], "temp_text": None, "note": NOTE}
    if temp is None or temp.get("state") != "OK" or temp.get("value") is None:
        return result
    result["temp_text"] = temp["value_text"]

    hits: dict[str, dict[str, dict]] = {}  # 条目 → 理由（按指标去重，保持先后）
    for rule in rules:
        entry = rule["entry"]
        if entry not in names or not _in_window(temp["value"], rule.get("temp", {})):
            continue
        reasons = hits.setdefault(entry, {})
        for key in rule.get("stressors", []):
            item = by_key.get(key)
            if item is not None and key not in reasons and _counts(item, now):
                reasons[key] = {k: item[k] for k in ("key", "name", "value_text", "unit", "level")}

    for entry in names:  # 资料文件里条目的顺序
        if entry not in hits:
            continue
        reasons = list(hits[entry].values())
        if reasons:
            joined = "、".join(f"{r['name']}（{LEVEL_TEXTS[r['level']]}）" for r in reasons)
            result["watch"].append({
                "entry": entry, "name": names[entry],
                "text": f"水温 {result['temp_text']}℃ 处于高发温度段，同时{joined}",
                "reasons": reasons,
            })
        else:
            result["season"].append({"entry": entry, "name": names[entry]})
    return result


def for_items(items: list[dict], now: datetime) -> dict | None:
    """读资料文件后判断；资料读不到或格式错时返回 None，不影响看板其他内容。"""
    try:
        # 延迟导入，避免 farm 与 admin 两个包在导入时互相牵连
        from huahai_iot_admin import koi_disease_guide

        catalog = koi_disease_guide.catalog()
        names = koi_disease_guide.entry_names()
        return evaluate(items, catalog["risk_rules"], names, catalog["version"], now)
    except Exception:
        log.warning("锦鲤病害资料读取失败，风险提示不显示", exc_info=True)
        return None
