"""二期 Task 10：地块的干旱等级、土壤 pH 档位、作物低温（设计稿 §9.1、§9.2），纯函数。"""

from datetime import date
from decimal import Decimal

from huahai_iot_admin.crop_admin import COLD_RULE_CROPS as ADMIN_COLD_RULE_CROPS
from huahai_iot_farm.ai_report_standards import COLD_RULE_CROPS
from huahai_iot_farm.ai_report_stats import crop_cold, drought_grade, soil_ph_band


def test_drought_ph_and_crop_cold_lines():
    D = Decimal
    assert [drought_grade(D(v), D("32"), "LOAM") for v in ("19.5", "17.0", "14.0", "11.0", "9.0")] == [
        None,
        "轻旱",
        "中旱",
        "重旱",
        "特旱",
    ]  # 相对湿度 60.9 / 53.1 / 43.8 / 34.4 / 28.1
    assert (
        drought_grade(D("17.0"), D("32"), "CLAY") == "中旱"
        and drought_grade(D("18.0"), D("32"), "SAND") is None
    )  # 黏土各线加 5；砂土减 5，56.3 不旱
    assert [soil_ph_band(D(v)) for v in ("4.4", "5.0", "6.0", "8.7")] == [
        "中度及以上酸化",
        "轻度酸化",
        "无酸化或碱化",
        "轻度碱化",
    ]
    assert crop_cold("lychee", date(2026, 12, 11), D("4.6")) == "达到荔枝寒害临界温度"
    assert crop_cold("lychee", date(2026, 10, 30), D("4.6")) is None  # 不在 11 月到 3 月
    assert crop_cold("cherry_tomato", date(2026, 12, 11), D("0.5")) == "轻霜冻"
    assert crop_cold("agarwood", date(2026, 12, 11), D("-3")) is None


def test_tomato_frost_band_boundaries():
    """§9.1 按裁定：每档含下限，轻霜冻含上限 1.0 ℃；更低（< −1.5 ℃）为重霜冻。"""
    day = date(2026, 12, 11)
    edges = ("1.0", "1.01", "0.0", "-0.01", "-1.5", "-1.51")
    got = {v: crop_cold("cherry_tomato", day, Decimal(v)) for v in edges}
    assert got == {"1.0": "轻霜冻", "1.01": None, "0.0": "轻霜冻", "-0.01": "中霜冻", "-1.5": "中霜冻",
                   "-1.51": "重霜冻"}


def test_cold_rule_crops_are_shared_with_admin_crop_page():
    """报告的低温判断和后台作物管理页的“低温判断 有 / 无”是同一份编码。"""
    assert ADMIN_COLD_RULE_CROPS is COLD_RULE_CROPS
    assert {"lychee", "longan", "cherry_tomato"} == COLD_RULE_CROPS
    assert crop_cold("longan", date(2027, 3, 1), Decimal("5.0")) == "达到龙眼寒害临界温度"
    assert crop_cold("c_0123456789ab", date(2026, 12, 11), Decimal("-5")) is None  # 后台新加的作物没有线
