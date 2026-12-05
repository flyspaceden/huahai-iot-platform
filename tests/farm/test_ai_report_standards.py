from decimal import Decimal

from huahai_iot_farm.ai_report_standards import (
    DISCLAIMER,
    DO_FLOOR,
    DO_HOURS,
    DO_MOST,
    NOTES,
    PH_RANGE,
    RAIN_GRADES,
    STANDARDS,
    WIND_GRADES,
)


def test_lines_match_the_design():
    assert RAIN_GRADES[2] == (Decimal("25.0"), "大雨")
    assert WIND_GRADES[0] == (6, Decimal("10.8"))
    assert Decimal("5") == DO_MOST
    assert Decimal("3") == DO_FLOOR
    assert DO_HOURS == 16
    assert (Decimal("6.5"), Decimal("8.5")) == PH_RANGE
    assert STANDARDS["WATER"][0] == "GB 11607-89"
    assert DISCLAIMER == "AI 分析仅作辅助参考；实测数据和化验单原件是依据。"
    assert all("国家标准" not in n or "从前一日 20 时" in n for n in NOTES)
