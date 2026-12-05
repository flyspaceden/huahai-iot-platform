"""AI 分析报告 PDF：两个版本只差报送单位和编号、没开的节整节不出现、文件安全写入。"""

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pdfplumber
import pytest

from huahai_iot_farm import ai_report_pdf
from huahai_iot_farm.ai_report_pdf import render

AT = datetime(2026, 12, 17, 6, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
FIXTURE = Path(__file__).parent / "fixtures" / "ai_report_payload.json"


@pytest.fixture
def payload():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def text_of(path):
    with pdfplumber.open(str(path)) as pdf:
        return "".join(page.extract_text() or "" for page in pdf.pages)


def test_insurer_and_company_versions_differ_only_in_party_and_number(tmp_path, payload):
    a, b = tmp_path / "a.pdf", tmp_path / "b.pdf"
    common = dict(version=1, generated_at=AT, regenerated=False, photo_root=None)
    render(payload, a, variant="INSURER", party="示例保险公司", report_no="AIR-M01-20261117-3FA9C1", **common)
    render(payload, b, variant="COMPANY", party="示例养殖公司", report_no="AIC-M01-20261117-77B2D0", **common)
    ta, tb = text_of(a), text_of(b)
    assert "示例保险公司" in ta and "示例保险公司" not in tb and "AIR-" not in tb
    assert ta.replace("示例保险公司", "X").replace("AIR-M01-20261117-3FA9C1", "N") == tb.replace(
        "示例养殖公司", "X"
    ).replace("AIC-M01-20261117-77B2D0", "N")
    assert "AI 分析仅作辅助参考；实测数据和化验单原件是依据。" in ta
    # AI 文字里的代称换回塘名，样稿标记不出现
    assert "2 号塘 11-24 最低 2.6" in ta and "塘口B" not in ta
    assert "格式样稿" not in ta and "第 1 页 / 共" in ta
    assert oct(a.stat().st_mode & 0o777) == "0o600"


def test_closed_sections_vanish_and_missing_data_is_said(tmp_path, payload):
    for key in ("alerts", "records", "photos"):
        payload.pop(key)
    payload["weather"] = None
    payload["water"] = None
    payload["ai"] = {"state": "OFF", "summary": [], "risks": []}
    out = tmp_path / "c.pdf"
    render(
        payload,
        out,
        variant="INSURER",
        party="示例保险公司",
        report_no="AIR-M01-20261117-3FA9C1",
        version=2,
        generated_at=AT,
        regenerated=True,
        photo_root=None,
    )
    t = text_of(out)
    assert "预警与处置记录" not in t and "现场照片" not in t and "本期预警" not in t
    assert "本期无气象站数据" in t and "本期未生成 AI 解读" in t
    assert "四、水质监测" in t and "无数据" in t
    assert "第 2 版，12 月 17 日重新生成" in t
    assert "无权限" not in t


def test_file_is_exclusive_and_removed_on_error(tmp_path, payload, monkeypatch):
    out = tmp_path / "d.pdf"
    out.write_bytes(b"old")
    args = dict(
        variant="COMPANY",
        party="示例养殖公司",
        report_no="AIC-M01-20261117-77B2D0",
        version=1,
        generated_at=AT,
        regenerated=False,
        photo_root=None,
    )
    with pytest.raises(FileExistsError):
        render(payload, out, **args)
    assert out.read_bytes() == b"old"  # 已有文件不被覆盖也不被删

    def boom(*_args, **_kwargs):
        raise RuntimeError("排版失败")

    monkeypatch.setattr(ai_report_pdf.SimpleDocTemplate, "build", boom)
    half = tmp_path / "e.pdf"
    with pytest.raises(RuntimeError):
        render(payload, half, **args)
    assert not half.exists()


def test_withheld_sections_leave_no_numbering_gap_or_weather_traces(tmp_path, payload):
    payload.pop("alerts")
    payload.pop("weather")
    payload["missing"] = ["2 号塘 11-25 完整率低于 95%"]
    payload["review"] = ["溶解氧低于 3 mg/L 1 次（2 号塘，11-24）"]
    payload["standards"] = [{"code": "GB 11607-89", "name": "渔业水质标准", "use": "溶解氧、pH"}]
    payload["photos"] = [
        {"asset_id": "bad", "taken_at": f"2026-12-0{i} 08:00", "unit": "1 号塘"} for i in range(1, 10)
    ]
    out = tmp_path / "f.pdf"
    render(
        payload,
        out,
        variant="COMPANY",
        party="示例养殖公司",
        report_no="AIC-M01-20261117-77B2D0",
        version=1,
        generated_at=AT,
        regenerated=False,
        photo_root=None,
    )
    t = text_of(out)
    # 节号连续：一 概况、二 一览、三 水质、四 风险、五 照片记录、六 数据说明
    assert "三、水质监测" in t and "四、灾害和病害风险提示" in t and "六、数据说明" in t and "七、" not in t
    assert "第一节小结和第四节风险提示" in t
    # 没开天气：完整率图没有气象站一行，口径说明也不讲气象
    assert "气象站" not in t and "20 时" not in t and "风速" not in t
    assert "0.3 mm" not in t and "平均气温" not in t
    # 读不了的照片最多列 6 行，其余并成一句
    assert t.count("照片无法读取") == 6 and "另有 3 张照片未放入报告" in t


def test_weather_mean_temperature_tile_and_rain_gauge_resolution_note(tmp_path, payload):
    out = tmp_path / "w.pdf"
    render(
        payload,
        out,
        variant="INSURER",
        party="示例保险公司",
        report_no="AIR-M01-20261117-3FA9C1",
        version=1,
        generated_at=AT,
        regenerated=False,
        photo_root=None,
    )
    t = text_of(out).replace("\n", "")
    # 第三节气象卡片：期内平均气温
    assert "平均气温" in t and "18.9 ℃" in t
    # 数据说明：设计稿 §7.4 的两条局限都写进口径说明
    assert "清零前最后一小段雨量可能没有计入" in t
    assert "雨量探头的分辨力约 0.3 mm，达不到气象自动站 0.1 mm 的指标。" in t


def test_base_without_weather_station(tmp_path, payload):
    payload["weather"] = None
    payload["completeness"]["rows"] = [r for r in payload["completeness"]["rows"] if r["key"] != "weather"]
    payload["missing"] = ["本基地无气象站"]
    out = tmp_path / "n.pdf"
    render(
        payload,
        out,
        variant="INSURER",
        party="示例保险公司",
        report_no="AIR-M01-20261117-3FA9C1",
        version=1,
        generated_at=AT,
        regenerated=False,
        photo_root=None,
    )
    t = text_of(out).replace("\n", "")
    assert "本期无气象站数据" in t and "本基地无气象站" in t
    assert "各塘口每日数据完整率" in t and "各塘口和气象站" not in t
    assert "气象站自动上报" not in t


def test_placeholder_sentences_render_with_pond_names(tmp_path, payload):
    """模型写占位符 → 程序换成证据原文（长名称、全角括注）→ PDF 里塘口代称换回塘名。"""
    from huahai_iot_farm.ai_report_llm import interpret

    class Fake:
        def _chat(self, prompt, body):
            return {
                "summary": [
                    {
                        "text": "{u2.do.min}，{u2.do.below3_minutes}，同期{weather.hazard.1}。",
                        "evidence_ids": ["u2.do.min", "u2.do.below3_minutes", "weather.hazard.1"],
                    }
                ],
                "risks": [
                    {"text": "{u2.do.min}，阴雨时可能再次缺氧，需核查增氧机。", "evidence_ids": ["u2.do.min"]}
                ],
            }, {}

    payload["ai"] = interpret({key: value for key, value in payload.items() if key != "ai"}, Fake())
    assert payload["ai"]["state"] == "READY" and len(payload["ai"]["risks"]) == 1
    out = tmp_path / "p.pdf"
    render(
        payload,
        out,
        variant="INSURER",
        party="示例保险公司",
        report_no="AIR-M01-20261117-3FA9C1",
        version=1,
        generated_at=AT,
        regenerated=False,
        photo_root=None,
    )
    flat = "".join(text_of(out).split())
    assert (
        "2号塘溶解氧最低值2.6mg/L（标准下限3），2号塘溶解氧低于3mg/L累计时长130分钟，"
        "同期灾害性天气：大雨2026-11-23日雨量31.8mm。"
    ) in flat
    assert "2号塘溶解氧最低值2.6mg/L（标准下限3），阴雨时可能再次缺氧，需核查增氧机。" in flat
    assert "塘口B" not in flat
