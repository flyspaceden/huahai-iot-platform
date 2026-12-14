"""锦鲤月度养殖报告 PDF：各章节按顺序出现、补录标注、空章节写“本月没有记录”、出错不留半成品。"""

import copy
import re
from datetime import date, datetime, timedelta

import pytest
from pypdf import PdfReader
from reportlab.platypus import CondPageBreak, KeepTogether, Paragraph, SimpleDocTemplate

from huahai_iot_farm import koi_monthly_pdf
from huahai_iot_farm.ai_report_pdf import _Story
from huahai_iot_farm.koi_monthly_pdf import NO_DATA, TEMPLATE_VERSION, TITLE, _band_cells, render

DAYS = [(date(2026, 11, 1) + timedelta(days=i)).isoformat() for i in range(30)]


def dt(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _daily(base: float, step: float, gaps=(3, 17)) -> list:
    return [None if i in gaps else round(base + step * ((i % 7) - 3), 2) for i in range(30)]


SAMPLE = {
    "month": "2026-11",
    "days": DAYS,
    "ranges_version": "2026-11-25.1",
    "overview": {
        "ponds": 3,
        "keeping": 42,
        "created": 5,
        "sold": 2,
        "culled": 1,
        "dead": 1,
        "alerts": 4,
        "completeness": 0.87,
        "lines": [
            "本月 3 口池水质有 2 天进入“注意”或“危险”，集中在 1 号池的氨氮。",
            "本月 12 条鱼有可比体长，平均长了 1.8 厘米。",
        ],
    },
    "ponds": [
        {
            "unit_id": "u-1",
            "name": "1 号池",
            "data_days": 28,
            "indicators": [
                {
                    "key": "temp",
                    "name": "水温",
                    "unit": "℃",
                    "source": "PROBE",
                    "mean": 18.42,
                    "min": 15.1,
                    "max": 21.3,
                    "data_days": 28,
                    "band_days": {"GREAT": 20, "OK": 6, "WARN": 2, "DANGER": 0},
                    "daily": _daily(18.4, 0.8),
                },
                {
                    "key": "do",
                    "name": "溶解氧",
                    "unit": "mg/L",
                    "source": "PROBE",
                    "mean": 7.6,
                    "min": 5.8,
                    "max": 9.1,
                    "data_days": 28,
                    "band_days": {"GREAT": 12, "OK": 15, "WARN": 1, "DANGER": 0},
                    "daily": _daily(7.6, 0.5),
                },
                {
                    "key": "tan",
                    "name": "氨氮",
                    "unit": "mg/L",
                    "source": "PROBE",
                    "mean": 0.08,
                    "min": 0.01,
                    "max": 0.31,
                    "data_days": 28,
                    "band_days": {"GREAT": 6, "OK": 18, "WARN": 3, "DANGER": 1},
                    "daily": _daily(0.08, 0.03),
                    "manual_readings": [{"date": "2026-11-12", "value": 0.3, "level": "DANGER"}],
                },
                {
                    "key": "ph",
                    "name": "pH",
                    "unit": "",
                    "source": "PROBE",
                    "mean": None,
                    "min": None,
                    "max": None,
                    "data_days": 0,
                    "band_days": {"GREAT": 0, "OK": 0, "WARN": 0, "DANGER": 0},
                    "daily": [None] * 30,
                },
                {
                    "key": "ec",
                    "name": "电导率",
                    "unit": "μS/cm",
                    "source": "PROBE",
                    "mean": 420.5,
                    "min": 380.0,
                    "max": 460.0,
                    "data_days": 28,
                    "band_days": None,
                    "daily": _daily(420.0, 10.0),
                },
                {
                    "key": "kh",
                    "name": "KH 碱度",
                    "unit": "mg/L",
                    "source": "MANUAL",
                    "mean": 95.0,
                    "min": 90.0,
                    "max": 100.0,
                    "data_days": 2,
                    "band_days": {"GREAT": 2, "OK": 0, "WARN": 0, "DANGER": 0},
                    "readings": [
                        {"date": "2026-11-03", "value": 90.0, "level": "GREAT"},
                        {"date": "2026-11-20", "value": 100.0, "level": "GREAT"},
                    ],
                },
            ],
        },
        {
            "unit_id": "u-2",
            "name": "2 号池",
            "data_days": 0,
            "indicators": [],
        },
    ],
    "alerts": {
        "total": 4,
        "rows": [
            {
                "pond": "1 号池",
                "metric": "氨氮",
                "count": 3,
                "worst": {"at": "2026-11-12 07:40", "level": "CRITICAL", "value": 1.2},
            },
            {
                "pond": "1 号池",
                "metric": "溶解氧",
                "count": 1,
                "worst": {"at": "2026-11-20 05:10", "level": "WARNING", "value": 4.8},
            },
        ],
    },
    "risks": [{"pond": "1 号池", "name": "烂鳃病", "days": 3}],
    "stock": {
        "opening": 40,
        "created": 5,
        "sold": 2,
        "culled": 1,
        "dead": 1,
        "restored": 1,
        "deleted": 0,
        "closing": 42,
        "changes": [
            {
                "kind": "DEAD",
                "code": "K-012",
                "variety": "红白",
                "pond": "1 号池",
                "recorded_on": "2026-12-05",
                "effective_on": "2026-11-28",
                "backfilled": True,
            },
            {
                "kind": "SOLD",
                "code": "K-020",
                "variety": "大正",
                "pond": "2 号池",
                "recorded_on": "2026-11-05",
                "effective_on": "2026-11-04",
                "backfilled": False,
            },
            {
                "kind": "CREATED",
                "code": "K-041",
                "variety": "昭和",
                "pond": None,
                "recorded_on": "2026-11-02",
                "effective_on": None,
                "backfilled": False,
            },
        ],
        "moves": [
            {
                "code": "K-003",
                "variety": "大正",
                "from": "1 号池",
                "to": "2 号池",
                "recorded_on": "2026-11-10",
                "effective_on": "2026-11-10",
                "backfilled": False,
            }
        ],
    },
    "growth": {
        "comparable": 12,
        "mean": 1.8,
        "by_variety": [
            {"variety": "红白", "count": 5, "mean": 2.1},
            {"variety": "大正", "count": 7, "mean": 1.6},
        ],
        "fastest": [
            {
                "code": "K-001",
                "variety": "红白",
                "pond": "1 号池",
                "before": 30.0,
                "after": 34.5,
                "delta": 4.5,
            }
        ],
        "slowest": [
            {
                "code": "K-009",
                "variety": "大正",
                "pond": "2 号池",
                "before": 41.0,
                "after": 41.2,
                "delta": 0.2,
            }
        ],
    },
    "scores": {
        "scored": 10,
        "bands": {"TOP10": 1, "TOP25": 3, "TOP50": 4, "REST": 2},
        "improved": [
            {"code": "K-001", "variety": "红白", "pond": "1 号池", "before": 70, "after": 82, "delta": 12}
        ],
        "declined": [],
    },
    "media": {
        "photos": 30,
        "fish_with_photos": 14,
        "videos": 2,
        "shows": [
            {
                "code": "K-001",
                "show_name": "示例品评会",
                "show_year": 2026,
                "class_name": "45 部",
                "placing": "优胜",
            }
        ],
    },
    "appendix": [
        {
            "code": f"K-{i:03d}",
            "variety": "红白",
            "sex": ("FEMALE", "MALE", None)[i % 3],
            "birth_year": 2024,
            "pond": "1 号池",
            "status": "DEAD" if i == 12 else "KEEPING",
            "length": 34.5,
            "growth": 4.5,
            "score": 82,
            "band": "TOP25",
            "photos": 3,
        }
        for i in range(1, 46)
    ],
}

SAMPLE_NO_FISH = copy.deepcopy(SAMPLE)
SAMPLE_NO_FISH["stock"].update(changes=[], moves=[])
SAMPLE_NO_FISH["growth"] = {"comparable": 0, "mean": None, "by_variety": [], "fastest": [], "slowest": []}
SAMPLE_NO_FISH["scores"] = {
    "scored": 0,
    "bands": {"TOP10": 0, "TOP25": 0, "TOP50": 0, "REST": 0},
    "improved": [],
    "declined": [],
}
SAMPLE_NO_FISH["media"] = {"photos": 0, "fish_with_photos": 0, "videos": 0, "shows": []}
SAMPLE_NO_FISH["appendix"] = []

AT = dt("2026-12-01T06:10:00+08:00")


def pdf_text(path) -> str:
    reader = PdfReader(str(path))
    return re.sub(r"\s+", "", "".join(page.extract_text() or "" for page in reader.pages))


def test_render_contains_sections_and_backfill_mark(tmp_path):
    render(SAMPLE, tmp_path / "r.pdf", company_name="示例锦鲤场", generated_at=AT)
    text = pdf_text(tmp_path / "r.pdf")
    for needle in (
        "锦鲤月度养殖报告",
        "2026年11月",
        "示例锦鲤场",
        "一、本月概况",
        "四、鱼群变化",
        "月初在养40+新建档5−卖出2−淘汰1−死亡1+改回在养1−删档0=月底在养42",
        "2026-11-28（补录）",
        "评分档：前10%档",
        "附表",
        "不是诊断",
    ):
        assert needle in text
    assert "全公司前10%" not in text
    # 章节按顺序出现
    order = [
        "一、本月概况",
        "二、水质",
        "三、预警和病害风险",
        "四、鱼群变化",
        "五、生长",
        "六、品相",
        "七、照片和参赛",
        "八、数据说明",
        "附表",
    ]
    positions = [text.index(t) for t in order]
    assert positions == sorted(positions)
    assert "87%" in text and "不评级" in text and "生成时间2026-12-0106:10" in text
    assert "第1页/共" in text and "指标分档标准版本2026-11-25.1" in text
    # 没有补录的那条（实际日期在本月）不标补录
    assert "2026-11-04（补录）" not in text
    assert TITLE == "锦鲤月度养殖报告" and TEMPLATE_VERSION == "koi-monthly-template-v1"


def test_render_empty_sections_say_no_record(tmp_path):
    render(SAMPLE_NO_FISH, tmp_path / "r.pdf", company_name="示例锦鲤场", generated_at=AT)
    text = pdf_text(tmp_path / "r.pdf")
    assert "本月没有记录" in text
    assert "本月0条鱼有可比体长" in text


def test_render_failure_leaves_no_file(tmp_path):
    with pytest.raises(KeyError):
        render({}, tmp_path / "r.pdf", company_name="示例锦鲤场", generated_at=AT)
    assert not (tmp_path / "r.pdf").exists()


def test_render_failure_after_file_created_removes_it(tmp_path, monkeypatch):
    # 文件已建好、写了一半时排版出错：半成品要删掉，异常照常抛出
    def broken_build(self, flowables, **kwargs):
        self.filename.write(b"%PDF-1.4 half")
        raise RuntimeError("排版出错")

    monkeypatch.setattr(SimpleDocTemplate, "build", broken_build)
    target = tmp_path / "r.pdf"
    with pytest.raises(RuntimeError, match="排版出错"):
        render(SAMPLE, target, company_name="示例锦鲤场", generated_at=AT)
    assert not target.exists()


def test_band_cells_say_no_data_when_indicator_has_no_data_days():
    zeros = {"GREAT": 0, "OK": 0, "WARN": 0, "DANGER": 0}
    assert _band_cells({"data_days": 0, "band_days": zeros}) == [NO_DATA, "", "", ""]
    assert _band_cells({"data_days": 0, "band_days": None}) == [NO_DATA, "", "", ""]
    assert _band_cells({"data_days": 2, "band_days": {**zeros, "GREAT": 2}}) == ["2", "0", "0", "0"]


def test_low_concentration_indicators_show_3_places(tmp_path):
    payload = copy.deepcopy(SAMPLE)
    tan = payload["ponds"][0]["indicators"][2]
    tan.update(
        mean=0.013,
        min=0.004,
        max=0.025,
        manual_readings=[{"date": "2026-11-12", "value": 0.017, "level": "GREAT"}],
    )
    render(payload, tmp_path / "r.pdf", company_name="示例锦鲤场", generated_at=AT)
    text = pdf_text(tmp_path / "r.pdf")
    assert "0.0130.0040.025" in text and "0.017" in text


def _titles_kept_with_body(flow) -> dict[str, str]:
    """每个小标题后面跟着什么：KEEP = 和表包在同一个 KeepTogether 里；COND = 前面有 CondPageBreak。"""
    found = {}
    for i, item in enumerate(flow):
        if isinstance(item, KeepTogether) and isinstance(item._content[0], Paragraph):
            found[item._content[0].getPlainText()] = "KEEP"
        elif isinstance(item, Paragraph) and i and isinstance(flow[i - 1], CondPageBreak):
            found[item.getPlainText()] = "COND"
    return found


def test_subtitles_stay_with_their_tables():
    story = _Story()
    story.sections = 3  # 鱼群变化是第四节
    koi_monthly_pdf._stock(story, SAMPLE["stock"])
    found = _titles_kept_with_body(story.flow)
    assert (found["变动明细"], found["换池"]) == ("KEEP", "KEEP")
    # 很长的表不整块挪页，改成“页底空间不够放表头和几行就换页”
    stock = copy.deepcopy(SAMPLE["stock"])
    stock["changes"] = stock["changes"][:1] * 30
    story = _Story()
    story.sections = 3  # 鱼群变化是第四节
    koi_monthly_pdf._stock(story, stock)
    found = _titles_kept_with_body(story.flow)
    assert (found["变动明细"], found["换池"]) == ("COND", "KEEP")


def test_manual_only_pond_quiet_ponds_and_number_formats(tmp_path):
    payload = copy.deepcopy(SAMPLE)
    payload["ponds"].append({
        "unit_id": "u-3", "name": "3 号池", "data_days": None,
        "indicators": [{
            "key": "nitrite", "name": "亚硝酸盐", "unit": "mg/L", "source": "MANUAL",
            "mean": 0.1, "min": 0.05, "max": 0.15, "data_days": 2, "band_days": None,
            "readings": [{"date": "2026-11-03", "value": 0.05, "level": "GREAT"},
                         {"date": "2026-11-03", "value": 0.15, "level": "WARN"},
                         {"date": "2026-11-09", "value": 0.1, "level": "OK"}],
        }],
    })
    payload["ponds"].append({"unit_id": "u-4", "name": "4 号池", "data_days": None, "indicators": []})
    payload["alerts"]["rows"][0]["worst"]["value"] = 0.125
    payload["growth"]["fastest"][0].update(before=29.0, after=30.0, delta=1.0)
    payload["growth"]["by_variety"][0]["mean"] = 2.0
    payload["appendix"][0].update(length=29.0, growth=-1.0)
    render(payload, tmp_path / "r.pdf", company_name="示例锦鲤场", generated_at=AT)
    text = pdf_text(tmp_path / "r.pdf")
    # 只有手工读数的池写手工测过的天数，不写“有水质数据无数据天”
    assert "3号池（本月有手工读数2天）" in text and "有水质数据无数据天" not in text
    # 一点记录都没有的池合成一句，不再各自排小标题和空表
    assert "以下鱼池本月没有水质记录：2号池、4号池" in text
    assert "2号池（本月有水质数据" not in text and "4号池手工读数" not in text
    assert "0.125" in text  # 预警读数保留 3 位
    assert "29.030.0+1.0" in text and "+2.0" in text and "29.0-1.0" in text  # 体长固定 1 位


def test_score_band_table_has_subtitle_kept_with_it():
    story = _Story()
    story.sections = 5  # 品相是第六节
    koi_monthly_pdf._scores(story, SAMPLE["scores"])
    assert _titles_kept_with_body(story.flow)["各评分档条数"] == "KEEP"
