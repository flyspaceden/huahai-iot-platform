"""只有塘口的报告与二、三期之前（基线 9f6f8f7）逐字一致。

同一组只有塘口的场景（两口塘、气象站、预警、养殖记录；授权分别为全开、不开检测资料、不开读数、不开天气），
用当前代码取数、按“未经 AI 挑选”写结论、排出保险版和公司版 PDF，再与 fixtures/ai_report_pond_only_base/ 里
用基线代码跑同一组场景得到的结果比对：
- PDF 抽出的文字逐字相同；
- 取数快照除了有意加的几处（二期：schema 升版、每个单元多一个 "type": "POND"；四期：预警每条多 key 和 type）
  以外完全相同。

基线结果的生成办法（不连库，只要基线的 src 目录）：
    git archive 9f6f8f7 src | tar -x -C /tmp/base
    uv run --extra dev --extra documents python tests/farm/test_ai_report_pond_identity.py /tmp/base/src \\
        tests/farm/fixtures/ai_report_pond_only_base
"""

import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).parent / "fixtures" / "ai_report_pond_only_base"
AT = datetime(2026, 12, 17, 6, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
VARIANTS = (("INSURER", "示例保险公司"), ("COMPANY", "示例水产公司"))


def _scenes():
    import test_ai_report_facts as f

    two = dict(
        f.CTX_ALL,
        units=[
            {"unit_id": f.POND, "name": "1号塘", "code": "1"},
            {"unit_id": f.POND2, "name": "2号塘", "code": "2"},
        ],
    )
    categories = {
        "all": f.ALL,
        "no_documents": [c for c in f.ALL if c != "DOCUMENTS"],
        "no_readings": ["PROFILE", "DOCUMENTS", "WEATHER"],
        "no_weather": ["PROFILE", "READINGS", "DOCUMENTS"],
    }
    water = {f.POND: f.do_rows(low_on="2026-11-24") + f.temp_rows() + f.ph_rows(), f.POND2: f.do_rows()}
    weather = f.weather_rows(rain_on={"2026-11-23": "31.8"}, wind={"2026-11-30": "18.0"}, hot_on="2026-11-25")
    records = [
        f.record("r1", "FEED", [(f.POND, "OBSERVATION", None)], primary=f.POND, feed="60.500"),
        f.record("r2", "MORTALITY", [(f.POND, "OUT", "12.000")]),
    ]
    for name, opened in categories.items():
        store = f.Store(
            context=dict(two, categories=opened),
            water=water,
            weather=weather,
            alerts=[dict(f.ALERT_HANDLED)],
            records=records,
        )
        yield name, store, f.JOB


def produce(work: Path) -> dict[str, str]:
    """跑全部场景，返回 {文件名: 内容}（快照 JSON 和两版 PDF 的文字）。"""
    import pdfplumber

    from huahai_iot_farm.ai_report_facts import extract
    from huahai_iot_farm.ai_report_llm import without_model
    from huahai_iot_farm.ai_report_pdf import render

    out = {}
    for name, store, job in _scenes():
        facts = extract(store, job)
        out[f"{name}.facts.json"] = json.dumps(
            facts, ensure_ascii=False, sort_keys=True, indent=1, default=str
        )
        facts["ai"] = without_model(facts, "OFF")
        for variant, party in VARIANTS:
            pdf = work / f"{name}.{variant}.pdf"
            render(
                facts,
                pdf,
                variant=variant,
                party=party,
                report_no="AIR-M01-20261117-3FA9C1",
                version=1,
                generated_at=AT,
                regenerated=False,
                photo_root=None,
            )
            with pdfplumber.open(str(pdf)) as document:
                out[f"{name}.{variant}.txt"] = "\n".join(page.extract_text() or "" for page in document.pages)
    return out


def _without_phase2_additions(text: str) -> dict:
    facts = json.loads(text)
    facts.pop("schema")
    for unit in facts["units"]:
        assert unit.pop("type", "POND") == "POND"
    # 四期有意加的：预警每条多 key（单元键）和 type（标题），只有塘口时只会是水质预警 / 设备离线
    keys = {unit["key"] for unit in facts["units"]}
    for item in (facts.get("alerts") or {}).get("items") or []:
        assert item.pop("key", None) in keys | {None}
        assert item.pop("type", "水质预警") in {"水质预警", "设备离线"}
    return facts


def test_pond_only_report_matches_the_pre_phase2_baseline(tmp_path):
    expected = {path.name: path.read_text(encoding="utf-8") for path in BASE_DIR.iterdir()}
    actual = produce(tmp_path)
    assert sorted(actual) == sorted(expected)
    for name, text in actual.items():
        if name.endswith(".txt"):
            assert text == expected[name], name
        else:
            assert json.loads(expected[name])["schema"] == "ai-report-facts-v1"
            assert _without_phase2_additions(text) == _without_phase2_additions(expected[name]), name


if __name__ == "__main__":  # 用指定的 src 目录生成基线结果
    source, target = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
    sys.path.insert(0, str(source))
    sys.path.insert(1, str(Path(__file__).parent))
    import huahai_iot_farm

    assert Path(huahai_iot_farm.__file__).resolve().is_relative_to(source), huahai_iot_farm.__file__
    target.mkdir(parents=True, exist_ok=True)
    for file_name, content in produce(target).items():
        (target / file_name).write_text(content, encoding="utf-8")
    for pdf in target.glob("*.pdf"):
        pdf.unlink()
