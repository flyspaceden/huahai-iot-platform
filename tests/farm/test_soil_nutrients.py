"""土壤氮磷钾化验值：认名字、认单位、分级（纯函数，不需要数据库）。"""

import json
from decimal import Decimal

from huahai_iot_farm.soil_nutrients import grade, items, nutrient_code, pick, unit_ok


def R(name, value, unit="mg/kg", qualifier="VALUE"):
    return {"name": name, "value": value, "unit": unit, "qualifier": qualifier}


def test_names_are_recognised_despite_brackets_and_spaces():
    good = ("碱解氮", "碱解氮(N)", " 水解性氮 ", "有效磷（P）", "速效钾 (K)")
    assert [nutrient_code(n) for n in good] == ["N", "N", "N", "P", "K"]
    bad = ("全氮", "全磷", "缓效钾", "有效磷（P2O5 计）", "速效钾(K2O)", "有机质",
           "有效磷（以P₂O₅计）", "速效钾（以K₂O计）")
    assert [nutrient_code(n) for n in bad] == [None] * 8


def test_only_mg_per_kg_counts():
    assert all(unit_ok(u) for u in ("mg/kg", " MG/KG ", "mg·kg-1", "mg·kg⁻¹", "毫克/千克"))
    assert not any(unit_ok(u) for u in ("g/kg", "%", "", None, "mg/L"))


def test_grades_and_boundaries():
    D = Decimal
    n_values = ("150.1", "150", "120", "119.9", "60", "30", "29.9")
    assert [grade("N", D(v)) for v in n_values] == [1, 2, 2, 3, 4, 5, 6]
    assert [grade("P", D(v)) for v in ("41", "20", "10", "5", "3", "2.9")] == [1, 2, 3, 4, 5, 6]
    assert [grade("K", D(v)) for v in ("201", "150", "100", "50", "30", "12")] == [1, 2, 3, 4, 5, 6]


def test_pick_and_items():
    picked = pick([R("有机质", "21.3", "g/kg"), R("速效氮", "70"), R("碱解氮", "85"), R("有效磷", "22.5"),
                   R("速效钾", "1.2", "g/kg"), R("速效钾", "<30", qualifier="LT"),
                   R("速效钾", "1e999999999")])
    assert {k: (v["name"], v["value"]) for k, v in picked.items()} == {
        "N": ("碱解氮", Decimal("85")), "P": ("有效磷", Decimal("22.5"))}
    n, p, k = items(picked)
    assert (n["grade_label"], n["hint"]) == ("四级偏低", "氮偏低，建议补充氮肥，具体用量请农技人员确定")
    assert (p["grade"], p["hint"], p["value_text"]) == (2, "磷含量充足", "22.5")
    assert (k["value_text"], k["grade"], k["hint"]) == (None, None, "这次化验没有这一项")
    assert "kg/亩" not in json.dumps([n, p, k], ensure_ascii=False)


def test_requires_field_sample_date():
    from huahai_iot_farm.soil_nutrients import requires_field_sample_date

    npk, other = [{"name": "有效磷"}], [{"name": "pH"}]
    empty = {"sample_date": None, "sampled_at": None, "report_date": None}
    assert requires_field_sample_date("FIELD", empty, npk)
    assert not requires_field_sample_date("FIELD", {**empty, "sampled_at": "2026-12-01T08:00:00+08:00"}, npk)
    assert not requires_field_sample_date("FIELD", {**empty, "report_date": "2026-12-01"}, npk)
    assert not requires_field_sample_date("FIELD", empty, other)
    assert not requires_field_sample_date("POND", empty, npk)
    assert not requires_field_sample_date(None, empty, npk)


def test_tiny_exponent_values_are_rejected():
    """mg/kg 的值不会小到 1e-7 以下：极小指数按无效处理，免得格式化出上百万位的字符串。"""
    picked = pick([R("碱解氮", "1e-1000000"), R("有效磷", "0.000001"), R("速效钾", "0")])
    assert {k: v["value"] for k, v in picked.items()} == {"P": Decimal("0.000001"), "K": Decimal("0")}
    assert "N" not in pick([R("碱解氮", "1e-7")])


def test_undated_count_only_counts_samples_the_report_could_use():
    """没填日期的份数只数报告真能用上的（pick 认得出数值的）：速效钾“未检出”、单位是 g/kg 的都不算。"""
    from huahai_iot_farm.soil_nutrient_reads import undated_count

    class Tx:
        org = "org"

        def all(self, sql, params):
            assert "IS NULL" in sql and params[1] == ["f"]
            return [
                {"document_id": "d1", "sample_id": "s1", "results": [R("速效钾", "未检出")]},
                {"document_id": "d2", "sample_id": "s2", "results": [R("速效钾", "1.2", "g/kg")]},
                {"document_id": "d3", "sample_id": "s3", "results": [R("速效钾", "<30", qualifier="LT")]},
                {"document_id": "d4", "sample_id": "s4", "results": [R("有效磷", "22.5")]},
                {"document_id": "d4", "sample_id": "s4", "results": [R("有效磷", "22.5")]},
            ]

    assert undated_count(Tx(), ["f"]) == 1


def test_range_text_and_short_label():
    from huahai_iot_farm.soil_nutrients import grade_short, range_text

    assert range_text("N", 1) == "高于 150 为丰富"
    assert range_text("N", 3) == "90–120 为中等"
    assert range_text("P", 4) == "5–10 为偏低"
    assert range_text("K", 6) == "低于 30 为极缺"
    assert grade_short(2) == "较丰富"


def test_range_text_covers_every_grade_with_each_elements_bounds():
    """每一级都有范围文字；同一级的范围和 grade() 的分界一致（磷、钾用自己的界线）。"""
    from huahai_iot_farm.soil_nutrients import grade_short, range_text

    assert [range_text("K", level) for level in range(1, 7)] == [
        "高于 200 为丰富", "150–200 为较丰富", "100–150 为中等",
        "50–100 为偏低", "30–50 为缺乏", "低于 30 为极缺",
    ]
    assert range_text("P", 2) == "20–40 为较丰富" and grade("P", Decimal("20")) == 2
    assert [grade_short(level) for level in range(1, 7)] == ["丰富", "较丰富", "中等", "偏低", "缺乏", "极缺"]
