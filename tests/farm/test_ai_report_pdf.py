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
