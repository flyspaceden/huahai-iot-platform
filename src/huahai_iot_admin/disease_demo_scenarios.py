"""Repeatable, labelled sensor and lab scenarios for the local demonstration."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

from .disease_demo_domain import Reading

START = datetime(2026, 9, 27, 8, tzinfo=UTC)
MAX_STEP = 36
SCENARIOS = (
    {
        "id": "water_baseline",
        "sector": "aquaculture",
        "label": "池塘日常变化",
        "summary": "淡水鲤鱼塘，水质保持在首批标准条款范围内。",
    },
    {
        "id": "water_decline",
        "sector": "aquaculture",
        "label": "低氧与pH异常",
        "summary": "低氧、pH越界后恢复；24小时规则会继续跟踪。",
    },
    {
        "id": "water_pathogen",
        "sector": "aquaculture",
        "label": "模拟病原检出",
        "summary": "KHV检测结果标记为演示检出，环境和病原证据分别显示。",
    },
    {
        "id": "water_parasite",
        "sector": "aquaculture",
        "label": "模拟寄生虫镜检",
        "summary": "鳃部镜检标记为演示检出；水质与寄生虫证据分别显示。",
    },
    {
        "id": "water_gap",
        "sector": "aquaculture",
        "label": "溶氧测点故障",
        "summary": "模拟读数失效，数据不足不显示为标准达标。",
    },
    {
        "id": "plant_baseline",
        "sector": "plant",
        "label": "番茄棚日常变化",
        "summary": "灌溉水基本项目和冠层观察指标保持平稳。",
    },
    {
        "id": "plant_warm_wet",
        "sector": "plant",
        "label": "暖湿与虫情增加",
        "summary": "叶面湿润增加，粉虱计数上升，但病毒检测未知。",
    },
    {
        "id": "plant_pathogen",
        "sector": "plant",
        "label": "虫媒与模拟检出",
        "summary": "虫媒增加并输入演示阳性检测结果。",
    },
    {
        "id": "plant_irrigation",
        "sector": "plant",
        "label": "灌溉水参数越界",
        "summary": "灌溉用水pH和水温违反首批国家标准条款。",
    },
    {
        "id": "plant_gap",
        "sector": "plant",
        "label": "叶面探头故障",
        "summary": "湿润读数失效，机理线索保持数据不足状态。",
    },
)
SCENARIO_BY_ID = {item["id"]: item for item in SCENARIOS}

METRICS = {
    "aquaculture": (
        ("water_temp", "水温", "℃"),
        ("do", "溶解氧", "mg/L"),
        ("ph", "池水pH", ""),
        ("salinity", "盐度", "‰"),
    ),
    "plant": (
        ("air_temp", "冠层气温", "℃"),
        ("leaf_wet_hours", "叶面湿润", "小时"),
        ("whiteflies", "粉虱计数", "只/板"),
        ("irrigation_ph", "灌溉水pH", ""),
        ("irrigation_temp", "灌溉水温", "℃"),
        ("soil_vwc", "根区含水量", "%VWC"),
    ),
}


def sample(scenario_id: str, seed: int, step: int) -> tuple[Reading, str]:
    if scenario_id not in SCENARIO_BY_ID or step < -23 or step > MAX_STEP:
        raise ValueError("unknown scenario or step")
    sector = SCENARIO_BY_ID[scenario_id]["sector"]
    rng = random.Random(f"{seed}:{scenario_id}:{step}")
    day_phase = (step + 8) % 24
    active = step >= 2
    evidence = "unknown"
    quality: dict[str, str] = {}
    if sector == "aquaculture":
        # Temperature and oxygen co-vary mildly to avoid independent random jumps.
        temp = 21.2 + (0.6 if 11 <= day_phase <= 17 else -0.25) + rng.uniform(-0.08, 0.08)
        dissolved = 6.3 - 0.12 * (temp - 21.2) + rng.uniform(-0.1, 0.1)
        ph = 7.3 + (0.13 if 11 <= day_phase <= 17 else -0.05) + rng.uniform(-0.04, 0.04)
        if scenario_id == "water_decline" and 2 <= step <= 4:
            dissolved = 2.65 + rng.uniform(-0.06, 0.06)
            ph = 8.7 + rng.uniform(-0.03, 0.03)
        if scenario_id == "water_pathogen" and active:
            evidence = "detected"
        if scenario_id == "water_gap" and step == 2:
            quality["do"] = "BAD"
            dissolved = None
        values = {
            "water_temp": round(temp, 2),
            "do": round(dissolved, 2) if dissolved is not None else None,
            "ph": round(ph, 2),
            "salinity": round(0.35 + rng.uniform(-0.02, 0.02), 2),
        }
    else:
        temp = 24.1 + (0.7 if 11 <= day_phase <= 17 else -0.4) + rng.uniform(-0.15, 0.15)
        wet = 1.0 if day_phase < 9 else 0.4
        flies = 1.0
        irrigation_ph = 7.0 + rng.uniform(-0.08, 0.08)
        irrigation_temp = 24.0 + rng.uniform(-0.2, 0.2)
        if scenario_id in {"plant_warm_wet", "plant_pathogen"} and 2 <= step <= 6:
            temp = 28.0 + rng.uniform(-0.25, 0.25)
            wet = 7.0 + rng.uniform(-0.4, 0.4)
            flies = 8.0 if scenario_id == "plant_warm_wet" else 12.0
        if scenario_id == "plant_pathogen" and active:
            evidence = "detected"
        if scenario_id == "plant_irrigation" and 2 <= step <= 5:
            irrigation_ph = 9.05 + rng.uniform(-0.02, 0.02)
            irrigation_temp = 36.0 + rng.uniform(-0.1, 0.1)
        if scenario_id == "plant_gap" and step == 2:
            quality["leaf_wet_hours"] = "BAD"
            wet = None
        values = {
            "air_temp": round(temp, 2),
            "leaf_wet_hours": round(wet, 2) if wet is not None else None,
            "whiteflies": flies,
            "irrigation_ph": round(irrigation_ph, 2),
            "irrigation_temp": round(irrigation_temp, 2),
            "soil_vwc": round(31.0 + rng.uniform(-0.4, 0.4), 2),
        }
    return Reading(START + timedelta(hours=step), values, quality or None), evidence
