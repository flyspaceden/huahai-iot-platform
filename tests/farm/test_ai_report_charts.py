"""AI 分析报告五张图：断线、分组、颜色稳定、能渲染成 PDF。"""

from reportlab.graphics import renderPDF
from reportlab.graphics.shapes import PolyLine

from huahai_iot_farm.ai_report_charts import completeness_chart, line_charts, weather_chart, wind_rose_chart


def polylines(d):
    return [n for n in d.getContents() if isinstance(n, PolyLine)]


def test_line_chart_breaks_on_missing_days_and_never_bridges():
    days = [f"2026-11-{d}" for d in range(17, 23)]
    [d] = line_charts("溶解氧日最低值", "mg/L", days, [("1 号塘", ["5.6", "5.5", None, None, "5.3", "5.2"])])
    assert len([p for p in polylines(d) if p.strokeColor.hexval() == "0x257de0"]) == 2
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
