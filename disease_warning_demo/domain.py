"""Evidence-labelled rules and candidate disease signals for the local demo.

Only the pH and dissolved-oxygen rules below represent clauses of GB 11607-1989.
The synthetic readings are assumed constant over their following one-hour interval.
That assumption is useful for an executable demonstration, but hourly field samples
alone cannot establish continuous compliance with a 24-hour standard.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from typing import Any

GB_SOURCE = {
    "id": "GB 11607-1989",
    "title": "渔业水质标准",
    "issuer": "国家环境保护局",
    "status": "现行（国家标准信息公共服务平台，2026-09-27核查）",
    "url": "https://www.mee.gov.cn/ywgz/fgbz/bz/bzwb/shjbh/shjzlbz/199003/W020061027513493926084.pdf",
    "clause": "3.1 表1 项目4、5",
}
PLANT_GB_SOURCE = {
    "id": "GB 5084-2021",
    "title": "农田灌溉水质标准",
    "issuer": "生态环境部、国家市场监督管理总局",
    "status": "现行（国家标准信息公共服务平台，2026-09-27核查）",
    "url": "https://www.mee.gov.cn/ywgz/fgbz/bz/bzwb/shjbh/shjzlbz/202102/W020230908393378970360.pdf",
    "clause": "4.1.1 表1 项目1、2",
}

RESEARCH = {
    "khv": {
        "label": "鲤疱疹病毒病 KHV",
        "url": "https://www.woah.org/fileadmin/Home/eng/Health_standards/aahm/current/chapitre_koi_herpesvirus.pdf",
        "note": "WOAH手册指出疾病表现与水温、宿主和应激相关；温度窗口不证明病毒存在。",
    },
    "parasite": {
        "label": "鱼类寄生虫综合管理",
        "url": "https://www.cambridge.org/core/journals/parasitology/article/control-of-parasitic-diseases-in-aquaculture/4A4DC7D211EE76852D5414CFC02E0CB3",
        "note": "Buchmann综述强调按具体寄生虫生活史和鱼体检测管理；低氧不能证明虫卵激活。",
    },
    "tylcv": {
        "label": "番茄黄化曲叶病毒 TYLCV",
        "url": "https://ipm.ucanr.edu/agriculture/tomato/tomato-yellow-leaf-curl/",
        "note": "UC IPM说明粉虱和带病移栽苗与传播相关；虫数权重只是演示假设。",
    },
    "bacterial_spot": {
        "label": "番茄细菌性斑点病",
        "url": "https://ipm.ucanr.edu/agriculture/tomato/bacterial-spot/",
        "note": "UC IPM说明暖湿条件有利于病害；演示中的小时和温度边界不是标准。",
    },
}


@dataclass(frozen=True)
class Reading:
    at: datetime
    values: dict[str, float | None]
    quality: dict[str, str] | None = None

    def value(self, key: str) -> float | None:
        value = self.values.get(key)
        if self.quality and self.quality.get(key) not in (None, "GOOD"):
            return None
        if value is None or isinstance(value, bool) or not isfinite(value):
            return None
        return value


def _rule(identifier: str, label: str, status: str, detail: str, evidence: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": identifier,
        "label": label,
        "status": status,
        "detail": detail,
        "evidence": evidence,
        "source": GB_SOURCE,
        "source_type": "NATIONAL_STANDARD",
    }


def evaluate_aquaculture_rules(history: list[Reading], water_type: str = "fresh") -> list[dict[str, Any]]:
    if not history:
        raise ValueError("a reading is required")
    current = history[-1]
    ph = current.value("ph")
    if water_type not in {"fresh", "marine"}:
        raise ValueError("unsupported water type")
    low = 6.5 if water_type == "fresh" else 7.0
    label = "淡水pH" if water_type == "fresh" else "海水pH"
    if ph is None:
        ph_rule = _rule(
            "gb_ph",
            label,
            "insufficient",
            "当前pH缺测或质量无效，无法评价。",
            {"value": None, "range": [low, 8.5]},
        )
    else:
        ph_rule = _rule(
            "gb_ph",
            label,
            "breach" if ph < low or ph > 8.5 else "pass",
            f"pH {ph:.2f}；适用范围 {low:.1f}–8.5。",
            {"value": round(ph, 2), "range": [low, 8.5]},
        )

    # The demo supplies one synthetic, piecewise-constant interval per hour.
    # For real telemetry, compliance requires a validated integration method.
    window = history[-24:]
    timestamps = [item.at for item in window]
    complete = (
        len(window) == 24
        and all(b - a == timedelta(hours=1) for a, b in zip(timestamps, timestamps[1:], strict=False))
        and all(item.value("do") is not None for item in window)
    )
    if not complete:
        do_rule = _rule(
            "gb_do_24h",
            "溶解氧24小时要求",
            "insufficient",
            "缺少连续24个有效的一小时模拟区间，无法评价完整窗口。",
            {"covered_hours": sum(item.value("do") is not None for item in window), "required_hours": 24},
        )
    else:
        levels = [item.value("do") for item in window]
        assert all(level is not None for level in levels)
        above_five = sum(level > 5 for level in levels if level is not None)
        minimum = min(level for level in levels if level is not None)
        breach = above_five < 16 or minimum < 3
        do_rule = _rule(
            "gb_do_24h",
            "溶解氧24小时要求",
            "breach" if breach else "pass",
            f"模拟连续24小时中 {above_five} 小时高于5 mg/L，"
            f"最低 {minimum:.1f} mg/L；要求至少16小时高于5，其他时间不低于3。",
            {"above_5_hours": above_five, "minimum": round(minimum, 2), "covered_hours": 24},
        )
    return [ph_rule, do_rule]


def evaluate_plant_rules(current: Reading) -> list[dict[str, Any]]:
    """Evaluate only two irrigation-water clauses, never claim full GB compliance."""
    result = []
    for identifier, label, key, low, high, unit in (
        ("gb_irrigation_ph", "灌溉用水pH", "irrigation_ph", 5.5, 8.5, ""),
        ("gb_irrigation_temp", "灌溉用水水温", "irrigation_temp", None, 35.0, "℃"),
    ):
        value = current.value(key)
        if value is None:
            status, detail = "insufficient", f"{label}缺测或质量无效，无法评价。"
        else:
            status = "breach" if (low is not None and value < low) or value > high else "pass"
            limit = f"{low}–{high}" if low is not None else f"≤{high:g}"
            detail = f"{label} {value:.2f}{unit}；表1要求 {limit}{unit}。"
        result.append(
            {
                "id": identifier,
                "label": label,
                "status": status,
                "detail": detail,
                "evidence": {"value": value, "min": low, "max": high},
                "source": PLANT_GB_SOURCE,
                "source_type": "NATIONAL_STANDARD",
            }
        )
    return result


def _signal(
    identifier: str,
    level: str,
    title: str,
    reason: str,
    source: dict[str, str],
    inputs: dict[str, Any],
    task: str,
) -> dict[str, Any]:
    return {
        "id": identifier,
        "level": level,
        "title": title,
        "reason": reason,
        "source": source,
        "source_type": "RESEARCH_WITH_DEMO_ASSUMPTIONS",
        "inputs": inputs,
        "task": task,
        "probability": None,
    }


def evaluate_aquaculture_signals(
    current: Reading, evidence: str, parasite_evidence: str = "unknown"
) -> list[dict[str, Any]]:
    temp = current.value("water_temp")
    do = current.value("do")
    in_window = temp is not None and 16 <= temp <= 25
    if temp is None:
        level, reason = "insufficient", "缺少有效水温，无法评价该病的环境表现条件。"
    elif evidence == "detected" and in_window:
        level, reason = (
            "high",
            "演示病原证据为已检出，且水温处于文献提及的疾病表现窗口；请复核样本与鱼体状况。",
        )
    elif in_window:
        level, reason = "watch", "水温处于该病可表现的窗口；尚无病原检出证据，这不是感染诊断。"
    else:
        level, reason = "low", "当前水温不在演示关注窗口；仍需结合引种和病原检查判断感染。"
    if do is not None and do < 3 and level == "low":
        level = "watch"
        reason = "低氧造成独立的宿主胁迫；不能据此推断病毒已存在。"
    if parasite_evidence == "detected":
        parasite_level = "high"
        parasite_reason = "演示鳃部镜检记录为检出寄生虫；须由专业人员鉴定种类并判断虫负荷。"
    elif do is None:
        parasite_level = "insufficient"
        parasite_reason = "溶氧数据无效，无法评价宿主胁迫；尚无寄生虫镜检结论。"
    elif do < 3:
        parasite_level = "watch"
        parasite_reason = "低氧是宿主胁迫线索；仅凭水质不能推断寄生虫或虫卵存在。"
    else:
        parasite_level = "low"
        parasite_reason = "暂无鳃部镜检证据；水质正常也不能排除寄生虫。"
    return [
        _signal(
            "khv",
            level,
            "鲤疱疹病毒病环境线索",
            reason,
            RESEARCH["khv"],
            {"water_temp": temp, "do": do, "pathogen_evidence": evidence},
            "巡查鱼体并按诊断方案采样",
        ),
        _signal(
            "parasite",
            parasite_level,
            "鳃部寄生虫调查线索",
            parasite_reason,
            RESEARCH["parasite"],
            {"do": do, "microscopy_evidence": parasite_evidence},
            "复核鳃部镜检并鉴定虫种",
        ),
    ]


def evaluate_plant_signals(current: Reading, evidence: str) -> list[dict[str, Any]]:
    temp = current.value("air_temp")
    wet = current.value("leaf_wet_hours")
    flies = current.value("whiteflies")
    if temp is None or wet is None:
        bacteria_level = "insufficient"
        bacteria_reason = "缺少冠层温度或叶面湿润时长。"
    elif 20 <= temp <= 32 and wet >= 6:
        bacteria_level = "high"
        bacteria_reason = (
            "暖湿组合满足本DEMO的观察假设；6小时和20–32℃是演示参数，不是国家标准或已校准发病阈值。"
        )
    elif wet >= 3:
        bacteria_level = "watch"
        bacteria_reason = "叶面持续湿润，建议巡查；环境线索不能确认细菌存在。"
    else:
        bacteria_level = "low"
        bacteria_reason = "当前叶面湿润时间较短，仍应关注苗种与症状。"
    if flies is None:
        virus_level, virus_reason = "insufficient", "缺少虫情记录。"
    elif evidence == "detected" and flies >= 5:
        virus_level = "high"
        virus_reason = "模拟样本标记为已检出，且粉虱计数增加；计数5是演示假设，现场须核验虫种与检测。"
    elif evidence == "detected":
        virus_level = "watch"
        virus_reason = "演示病原证据已检出；当前虫情下降不能清除既有感染线索。"
    elif flies >= 5:
        virus_level = "watch"
        virus_reason = "粉虱计数上升，但没有带毒检测结果；不能推断番茄已经感染病毒。"
    else:
        virus_level = "low"
        virus_reason = "当前粉虱计数较低；苗源和周边感染仍需另行核查。"
    return [
        _signal(
            "bacterial_spot",
            bacteria_level,
            "番茄细菌性斑点病环境线索",
            bacteria_reason,
            RESEARCH["bacterial_spot"],
            {"air_temp": temp, "leaf_wet_hours": wet},
            "检查叶片斑点并留样",
        ),
        _signal(
            "tylcv",
            virus_level,
            "番茄黄化曲叶病毒传播线索",
            virus_reason,
            RESEARCH["tylcv"],
            {"whiteflies": flies, "pathogen_evidence": evidence},
            "复核粉虱种类并检测可疑植株",
        ),
    ]
