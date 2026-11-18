from copy import deepcopy
from datetime import UTC, datetime

from pypdf import PdfReader
from test_quality_report_comparison import channel, identity, snapshot, window
from test_quality_report_pdf import sample_payload

from huahai_iot_farm.quality_report_comparison import compare_periods
from huahai_iot_farm.quality_report_pdf import render_report


def comparison_payload():
    payload = sample_payload()
    payload["title"] = "海湾基地34号塘两期对比报告"
    a = snapshot([channel("7", minimum="5", maximum="8", range="3")], feeding_kg="100", quantity_unit=None)
    b = snapshot([channel("5", minimum="3", maximum="6", range="3")], feeding_kg="0", quantity_unit=None)
    unknown = channel("1", label="未对齐酸碱度探头", comparison_identity=None, unit="pH", metric_code=41203)
    a["summary"]["monitoring"]["channels"].append(unknown)
    a["summary"]["weather"] = {
        "observed": {
            "stations": [
                {
                    "station_id": "base-air",
                    "station_name": "海湾基地环境",
                    "channels": [
                        channel(
                            "5",
                            label="空气温度",
                            unit="℃",
                            metric_code=41101,
                            comparison_identity=identity(scope_id="base-air", unit="℃", metric_code=41101),
                            statistic_kind="SAMPLE_VALUES",
                        )
                    ],
                }
            ]
        }
    }
    b["summary"]["weather"] = deepcopy(a["summary"]["weather"])
    b["summary"]["weather"]["observed"]["stations"][0]["channels"][0]["mean"] = "0"
    current, reference = window(2), window()
    current["time_to"] = datetime(2026, 10, 5, 0, 0, 0, 123456, tzinfo=UTC)
    result = compare_periods(a, b, current_window=current, reference_window=reference)
    payload["summary"]["comparison"] = result
    payload.update(time_from=current["time_from"].isoformat(), time_to=current["time_to"].isoformat())
    return payload


def text(path):
    return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)


def test_period_pdf_shows_actual_local_windows_and_frozen_differences_without_mutating_payload(tmp_path):
    payload = comparison_payload()
    before = deepcopy(payload)
    target = tmp_path / "comparison.pdf"
    render_report(payload, target)
    result = text(target)
    assert "两期比较" in result
    for literal in [
        "2026-10-03 08:00:00+08:00",
        "2026-10-05 08:00:00.123456+08:00",
        "2026-10-01 08:00:00+08:00",
        "水质采样对比",
        "基地环境对比",
        "生产记录对比",
        "预警记录对比",
        "未对齐酸碱度探头",
        "空气温度",
        "均值差：2",
        "本期－对照期",
    ]:
        assert literal in result.replace("\n", "")
    assert "来源未对齐" in result and "数量单位未明" in result
    assert "改善率" not in result and "AI" not in result
    assert payload == before


def test_unaligned_raw_and_missing_samples_never_print_numeric_delta_or_invent_zero(tmp_path):
    payload = comparison_payload()
    compared = payload["summary"]["comparison"]
    unknown = compared["water"][1]
    unknown["differences"] = {"mean": "777.987654"}
    no_samples = deepcopy(compared["water"][0])
    no_samples.update(label="无有效采样测点", state="NO_VALID_SAMPLES", differences={"mean": "666.543210"})
    no_samples["current"].update(valid_count=0, mean="555.123456", minimum="555.123456", maximum="555.123456")
    no_samples["reference"] = None
    compared["water"].append(no_samples)
    raw = deepcopy(compared["environment"][0])
    raw.update(label="风向原值测点", state="RAW_ONLY", differences={"mean": "444.123456"})
    for side in ("current", "reference"):
        raw[side].update(
            statistic_kind="RAW_LAST_ONLY",
            last_value=0,
            last_at="2026-10-04T00:00:00Z",
            mean="333.123456",
            minimum="333.123456",
            maximum="333.123456",
        )
    compared["environment"].append(raw)
    target = tmp_path / "unknown.pdf"
    render_report(payload, target)
    result = text(target)
    for forged in ["777.987654", "666.543210", "555.123456", "444.123456", "333.123456"]:
        assert forged not in result
    assert "无有效采样" in result and "无对应资料" in result and "末次原值：0" in result
    assert "数量单位未明" in result and "100%" not in result


def test_plain_pdf_v7_adds_weight_availability_without_comparison_changes(tmp_path):
    import hashlib

    payload = sample_payload()
    original = tmp_path / "plain.pdf"
    render_report(payload, original)
    assert (
        hashlib.sha256(text(original).encode()).hexdigest()
        == "d8df8854d8efb8307489c0778a14f29b48df3e2cef64fe0322b8c4487d4351b8"
    )
    assert "本版未统计" in text(original)
    payload["summary"]["comparison"] = None
    empty = tmp_path / "none.pdf"
    render_report(payload, empty)
    assert original.read_bytes() == empty.read_bytes()
    assert "两期比较" not in text(original)


def long_comparison_payload():
    payload = comparison_payload()
    compared = payload["summary"]["comparison"]
    base = deepcopy(compared["water"][0])
    for index in range(18):
        item = deepcopy(base)
        item.update(label="独立采样测点" + str(index + 1), state="UNPAIRED", reference=None, differences={})
        item["notes"] = [{"code": "SOURCE_NOT_ALIGNED", "message": "来源及位置未唯一对齐，仅并列原统计。"}]
        compared["water"].append(item)
    compared["water"][-1]["label"] = "末项合成测点"
    return payload


def test_long_comparison_tables_repeat_headers_and_keep_last_row_and_page_bounds(tmp_path):
    import pdfplumber

    payload = long_comparison_payload()
    target = tmp_path / "long.pdf"
    render_report(payload, target)
    reader = PdfReader(target)
    assert len(reader.pages) >= 4
    assert "末项合成测点" in text(target).replace("\n", "")
    with pdfplumber.open(target) as document:
        for page in document.pages:
            for word in page.extract_words():
                assert 39 <= word["x0"] < word["x1"] <= page.width - 33
                assert 12 <= word["top"] < word["bottom"] <= page.height - 12
            if "独立采样测点" in (page.extract_text() or ""):
                assert "对照期" in page.extract_text() and "差值" in page.extract_text()


def test_insufficient_comparison_keeps_unknowns_and_does_not_fill_empty_counts(tmp_path):
    payload = comparison_payload()
    value = payload["summary"]["comparison"]
    value.update(state="INSUFFICIENT", water=[], environment=[], production=[], alerts={})
    target = tmp_path / "insufficient.pdf"
    render_report(payload, target)
    segment = text(target).split("两期比较", 1)[1].split("程序分析", 1)[0]
    assert "资料不足，未形成可证差值" in segment
    assert "未提供可对照的采样资料" in segment and "未提供可对照的生产记录" in segment
    assert "未提供" in segment and "均值差：0" not in segment and "0 kg" not in segment


def test_comparison_local_instants_keep_repeated_hour_offsets_and_missing_zone_unknown():
    from huahai_iot_farm.quality_report_pdf import _period_time

    assert _period_time("2026-11-01T05:30:00Z", "America/New_York") == "2026-11-01 01:30:00-04:00"
    assert _period_time("2026-11-01T06:30:00Z", "America/New_York") == "2026-11-01 01:30:00-05:00"
    assert _period_time("2026-11-01T05:30:00Z", None) == "时间依据未确认"
