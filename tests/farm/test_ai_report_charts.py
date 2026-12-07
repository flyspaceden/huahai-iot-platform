"""AI 分析报告五张图：断线、分组、颜色稳定、能渲染成 PDF。"""

import pytest
from reportlab.graphics import renderPDF
from reportlab.graphics.shapes import Circle, Line, PolyLine, String

from huahai_iot_farm.ai_report_charts import (
    completeness_chart,
    line_charts,
    nutrient_chart,
    weather_chart,
    wind_rose_chart,
)


def polylines(d):
    return [n for n in d.getContents() if isinstance(n, PolyLine)]


def texts(d):
    return [n.text for n in d.getContents() if isinstance(n, String)]


def test_line_chart_breaks_on_missing_days_and_never_bridges():
    days = [f"2026-11-{d}" for d in range(17, 25)]
    # 中间缺两天、最后两天停报：断成两段，且停报后的空档里不能有任何彩色线
    [d] = line_charts(
        "溶解氧日最低值", "mg/L", days, [("1 号塘", ["5.6", "5.5", None, None, "5.3", "5.2", None, None])]
    )
    assert len([p for p in polylines(d) if p.strokeColor.hexval() == "0x257de0"]) == 2
    colored = [n for n in d.getContents() if isinstance(n, Line) and n.strokeColor.hexval() == "0x257de0"]
    assert all(n.y1 > d.height - 20 for n in colored)  # 只剩标题行的图例短线
    assert renderPDF.drawToString(d)[:4] == b"%PDF"


def test_more_than_four_series_split_into_small_multiples_with_stable_colors():
    days = ["2026-11-17", "2026-11-18"]
    series = [(f"{i} 号塘", ["5.0", "5.1"]) for i in range(1, 7)]
    index = {name: i % 4 for i, (name, _) in enumerate(series)}
    got = line_charts("水温日平均", "℃", days, series, color_index=index)
    assert len(got) == 2
    # 第 5、6 口塘在第二张图里沿用 color_index 给的颜色（0、1 号色）
    assert [p.strokeColor.hexval() for p in polylines(got[1])] == ["0x257de0", "0xf47230"]


def test_other_charts_render():
    rows = [{"key": "u1", "label": "1 号塘", "daily": ["100.0", None, "96.0"], "overall": "98.0"}]
    weather = {
        "days": ["2026-11-17", "2026-11-18", "2026-11-19"],
        "tmax": ["27.4", None, "25.0"],
        "tmin": ["18.2", None, "16.0"],
        "tmean": ["22.9", None, "20.1"],
        "wind_max": ["3.8", None, "11.2"],
        "rain": [{"mm": "0.0", "incomplete": False}, None, {"mm": "31.8", "incomplete": True}],
        "tmax_period": {"value": "27.4", "day": "2026-11-17"},
        "tmin_period": {"value": "16.0", "day": "2026-11-19"},
        "wind_max_period": {"value": "11.2", "day": "2026-11-19"},
    }
    for d in (
        completeness_chart(["2026-11-17", "2026-11-18", "2026-11-19"], rows),
        wind_rose_chart(["0.0625"] * 16),
        weather_chart(weather),
    ):
        assert renderPDF.drawToString(d)[:4] == b"%PDF"


def test_bad_input_raises_and_empty_data_says_no_data():
    days = ["2026-11-17", "2026-11-18"]
    with pytest.raises(ValueError):  # (说明, 数值) 写反
        line_charts("溶解氧日最低值", "mg/L", days, [("1 号塘", ["5", "5"])], refs=[("标准", "5")])
    with pytest.raises(ValueError):  # 同一张图两条线同色
        line_charts(
            "水温",
            "℃",
            days,
            [("1 号塘", ["5", "5"]), ("2 号塘", ["5", "5"])],
            color_index={"1 号塘": 0, "2 号塘": 4},
        )
    [d] = line_charts("水温", "℃", days, [("1 号塘", [None, None])])
    assert "无数据" in texts(d)
    rows = [{"key": "u1", "label": "1 号塘", "daily": [None, None], "overall": None}]
    assert "无数据" in texts(completeness_chart(days, rows))
    empty = weather_chart({"days": days, "rain": [None, None]})
    assert texts(empty).count("无数据") == 3


def test_split_line_charts_can_share_one_y_axis():
    days = ["2026-11-17", "2026-11-18"]
    pooled = ["1.0", "2.0", "9.0", "10.0"]
    [low] = line_charts("溶解氧", "mg/L", days, [("1 号塘", ["1.0", "2.0"])], y_values=pooled)
    [high] = line_charts("溶解氧", "mg/L", days, [("2 号塘", ["9.0", "10.0"])], y_values=pooled)

    def axis(d):
        return [s for s in texts(d) if s.replace(".", "").isdigit()]

    assert axis(low) == axis(high) and "10" in axis(low) and "0" in axis(low)


def y_ticks(d):
    """左侧纵轴刻度数字（画在 x0 - 4 处、右对齐）。"""
    labels = [n for n in d.getContents() if isinstance(n, String) and n.textAnchor == "end"]
    return [float(n.text) for n in labels if n.x == 26]


def test_narrow_range_is_widened_to_metric_minimum_span():
    days = ["2026-11-17", "2026-11-18", "2026-11-19"]
    # 水温只在 23.8–24.0 之间：纵轴至少跨 2 ℃，且以数据为中心
    [d] = line_charts("水温逐日平均", "℃", days, [("1 号塘", ["23.8", "24.0", "23.9"])], metric="water_temp")
    ticks = y_ticks(d)
    assert ticks[-1] - ticks[0] >= 2 and ticks[0] <= 23.8 and ticks[-1] >= 24.0
    assert ticks[0] >= 22 and ticks[-1] <= 26
    # 不给 metric 时维持原样（只覆盖数据）
    [raw] = line_charts("水温逐日平均", "℃", days, [("1 号塘", ["23.8", "24.0", "23.9"])])
    assert y_ticks(raw)[-1] - y_ticks(raw)[0] < 2
    # 溶解氧贴近 0：撑开到 2 mg/L 但不低于 0
    [do] = line_charts("溶解氧逐日最低值", "mg/L", days, [("1 号塘", ["0.1", "0.3", "0.2"])], metric="do")
    ticks = y_ticks(do)
    assert ticks[0] == 0 and ticks[-1] - ticks[0] >= 2
    # pH 至少 1
    [ph] = line_charts("pH", "", days, [("1 号塘", ["7.5", "7.6", "7.5"])], metric="ph")
    assert y_ticks(ph)[-1] - y_ticks(ph)[0] >= 1


def test_weather_air_temperature_axis_spans_at_least_five_degrees():
    days = ["2026-11-17", "2026-11-18"]
    weather = {
        "days": days,
        "tmax": ["24.1", "24.2"],
        "tmin": ["23.9", "24.0"],
        "tmean": ["24.0", "24.1"],
        "rain": [None, None],
        "wind_max": [None, None],
    }
    d = weather_chart(weather)
    # (a) 气温面板的刻度在最上方：取纵坐标最高的那组刻度
    labels = [n for n in d.getContents() if isinstance(n, String) and n.textAnchor == "end" and n.x == 26]
    top = [float(n.text) for n in labels if n.y > d.height - 120]
    assert max(top) - min(top) >= 5


def test_rain_days_are_shaded_grey_and_absent_without_bands():
    """图 4：bands[i] 为真的那一天画浅灰底，连续的并成一块并写“至……降雨”；不给 bands 就不画灰底。"""
    from reportlab.graphics.shapes import Rect

    days = [f"2026-11-{d}" for d in range(17, 27)]
    series = [("荔枝一区", ["24.1", "23.8", "23.0", "30.2", "31.0", "29.5", "28.0", "27.1", "26.4", "25.8"])]
    bands = [False, False, False, True, True, False, False, False, False, True]
    [d] = line_charts("土壤湿度", "%", days, series, metric="soil_humidity", bands=bands)
    grey = [n for n in d.getContents() if isinstance(n, Rect) and n.fillColor.hexval() == "0xf0f3f5"]
    assert len(grey) == 2 and grey[0].width == pytest.approx(2 * grey[1].width)
    assert "11-20 至 11-21 降雨" in texts(d)
    [plain] = line_charts("土壤湿度", "%", days, series, metric="soil_humidity")
    assert not [n for n in plain.getContents() if isinstance(n, Rect)]
    assert renderPDF.drawToString(d)[:4] == b"%PDF"


def test_nutrient_chart_draws_only_plots_with_values():
    d = nutrient_chart([{"label": "地块A", "N": "85", "P": "22.5", "K": None},
                        {"label": "地块B", "N": None, "P": None, "K": None}])
    assert renderPDF.drawToString(d)[:4] == b"%PDF"
    assert sum(isinstance(n, Circle) for n in d.getContents()) == 2
    # 超出色带右端的画在右端并照写数值
    def dot(value):
        row = {"label": "地块A 荔枝一区", "name": "荔枝一区", "N": value, "P": None, "K": None}
        d = nutrient_chart([row])
        [c] = [n for n in d.getContents() if isinstance(n, Circle)]
        return c.cx, texts(d)

    (edge, _), (far, shown) = dot("180"), dot("260")
    assert far == edge and dot("150")[0] < edge and "荔枝一区 260" in shown


def test_nutrient_dot_sits_inside_the_band_grade_gives_and_uses_the_field_name():
    """落在分级界线上的值（N 150、P 40、K 200 属二级；N 120 也属二级、N 30 属五级）
    画在 grade() 给的那一段色带里；点旁写地块真名（与表格一致），不写代称。"""
    from decimal import Decimal

    from reportlab.graphics.shapes import Rect

    from huahai_iot_farm.ai_report_charts import NPK_SHADES
    from huahai_iot_farm.soil_nutrients import grade

    for code, value in (("N", "150"), ("P", "40"), ("K", "200"), ("N", "120"), ("N", "30"), ("K", "260")):
        row = {"label": "地块A 荔枝一区", "name": "荔枝一区", "N": None, "P": None, "K": None, code: value}
        d = nutrient_chart([row])
        [c] = [n for n in d.getContents() if isinstance(n, Circle)]
        panel = "NPK".index(code)
        band = NPK_SHADES[6 - grade(code, Decimal(value))]
        rects = sorted(
            (n for n in d.getContents() if isinstance(n, Rect) and n.fillColor == band and n.height > 10),
            key=lambda n: n.x,
        )
        r = rects[panel]
        assert r.x <= c.cx - c.r and c.cx + c.r <= r.x + r.width, (code, value)
        assert f"荔枝一区 {value}" in texts(d) and not any(t.startswith("地块A ") for t in texts(d)[1:])
