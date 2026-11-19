import copy
import hashlib
import stat

import pytest
from pypdf import PdfReader

from huahai_iot_farm.quality_report_pdf import render_report


def sample_payload():
    return {
        "report_id": "local-report-001", "version": 2, "status": "FORMAL",
        "title": "海湾基地34号塘养殖报告", "date_from": "2026-10-01",
        "date_to": "2026-10-20", "time_zone": "Asia/Shanghai",
        "data_cutoff_at": "2026-10-21T00:00:00Z", "sources_sha256": "a" * 64,
        "pdf_sha256": "f" * 64, "test_only": True,
        "scope": {"organization_id": "company-1", "organization_name": "本地合成公司",
                  "base_name": "海湾基地", "unit_names": ["34号塘"],
                  "unit_ids": ["pond-34"], "batch_code": None},
        "summary": {
            "production": {"records": 4, "feeding_kg": "123.4500", "stock_count": None,
                           "mortality_count": "5", "harvest_count": None,
                           "transfer_in_count": "30", "transfer_out_count": None,
                           "estimated_records": 1, "unreviewed_records": 2},
            "monitoring": {"sample_count": 15, "valid_samples": 12, "excluded_samples": 3,
                           "channels": [], "standard_comparisons": []},
            "lab": {"documents_count": 1, "results": [
                {"name": "项目甲", "raw_result": "未检出", "unit": "mg/kg",
                 "qualifier": "NOT_DETECTED", "value": None, "lod": "0.005",
                 "outcome": "FAIL", "reason": "其中一条适用条款不符合。",
                 "comparisons": [
                     {"standard_number": "已核标准甲", "standard_version": 1,
                      "clause_page": 3, "outcome": "PASS", "reason": "第一条符合。"},
                     {"standard_number": "已核标准乙", "standard_version": 2,
                      "clause_page": 5, "outcome": "FAIL", "reason": "第二条不符合。"},
                 ]},
            ]},
            "alerts": {"count": 2}, "photos": {"count": 3, "unknown_date_count": 1},
            "issues": [{"code": "GAP", "message": "部分时段缺少有效采样。"}],
        },
        "narrative": {"state": "READY", "items": [
            {"title": "资料观察", "text": "本区间有投喂记录，仍有资料待核对。",
             "kind": "OBSERVATION", "evidence_ids": ["record-1"]},
        ], "reason": None},
        "evidence": [{"id": "record-1", "label": "10月1日投喂记录",
                      "source_id": "production-1", "revision_id": "revision-2"}],
    }


def text(path):
    return "\n".join(page.extract_text() for page in PdfReader(path).pages)


def test_pdf_shows_recorded_transfer_weight_and_marks_missing_without_replacing_old_version(tmp_path):
    payload = sample_payload()
    old = tmp_path / "previous.pdf"
    render_report(payload, old)
    original = old.read_bytes()
    payload["version"] += 1
    payload["summary"]["production"].update(
        transfer_in_weight_kg="12.5", transfer_in_missing_weight_lines=1,
        transfer_out_weight_kg=None, transfer_out_missing_weight_lines=2,
    )
    new = tmp_path / "transfer-weight.pdf"
    render_report(payload, new)
    result = text(new).replace("\n", "")
    assert "已记转入重量（公斤）" in result and "12.5（1 条未记录重量）" in result
    assert "已记转出重量（公斤）" in result and "未记录（2 条未记录重量）" in result
    assert "已记转入重量" not in text(old) and old.read_bytes() == original


def observed_weather_payload():
    payload = sample_payload()
    values = {"sample_count": 3, "valid_count": 2, "excluded_count": 1,
              "minimum": "0", "maximum": "31.50", "mean": "15.75", "range": "31.50",
              "last_value": "31.50", "last_at": "2026-10-29T00:00:00Z"}
    channel = {**values, "key": "temperature-1", "label": "气温探头一", "unit": "℃",
               "point_id": "point-1", "channel_id": "channel-1", "source_version": 2,
               "config_revision": 4, "statistic_kind": "SAMPLE_VALUES",
               "statistic_note": "样本均值，不是时间加权均值；未补缺测",
               "excluded_reasons": {"测试来源，未纳现场统计": 1},
               "daily": [{**values, "date": "2026-10-29", "hours": [
                   {**values, "name": "08时（+0800）"}]}]}
    raw = {**values, "key": "wind-2", "label": "风向探头二", "unit": "°",
           "point_id": "point-2", "channel_id": "channel-2", "source_version": 3,
           "config_revision": 5, "statistic_kind": "RAW_LAST_ONLY",
           "statistic_note": "仅呈现末次原始值，不计算方向均值或振幅", "mean": "999.1234",
           "minimum": "111.2345", "maximum": "888.4567", "last_value": "350", "daily": []}
    payload["summary"]["weather"] = {
        "state": "SAVED_FORECAST", "forecast_batches": 2, "forecast_points": 24,
        "temperature_min_c": None, "temperature_max_c": "32", "invalid_fields": 0,
        "basis": "已保存预报数值范围，不代表实际发生天气", "observed_state": "AVAILABLE",
        "issues": [], "observed": {
            "basis": "各基地配置生效窗内可证归属的环境实测，不代表塘水质或预报",
            "stations": [{"station_name": "海湾基地", "state": "AVAILABLE",
                          "business_timezone": "Asia/Shanghai", "sample_count": 6,
                          "valid_samples": 4, "excluded_samples": 2,
                          "source_coverage_state": "PARTIAL",
                          "source_coverage_note": "仅表示来源配置生效窗覆盖，不代表采样无缺测",
                          "daily_state": "KNOWN", "channels": [channel, raw]}],
        },
    }
    return payload


def test_environment_observed_separate_sources_raw_only_and_frozen_period(tmp_path):
    payload = observed_weather_payload()
    payload["scope"].update(batch_code="原批次", batch_status="ACTIVE", period_correction_only=True)
    before = copy.deepcopy(payload)
    path = tmp_path / "observed-weather.pdf"
    render_report(payload, path)
    result = text(path)
    for term in ["预报", "基地环境实测", "气温探头一", "风向探头二", "31.50", "350",
                 "2026-10-29", "08时", "仅表示来源配置", "不代表采样无缺测", "point-1", "point-2",
                 "本版仅更正原统计范围", "完整批次报告待再次结批"]:
        assert term in result.replace("\n", "")
    assert "排除采样：测试来源，未纳现场统计（1 条）" in result.replace("\n", "")
    for forged_statistic in ["999.1234", "111.2345", "888.4567"]:
        assert forged_statistic not in result
    assert "未配置气象站" not in result
    assert payload == before


def test_environment_old_version_unknown_and_unknown_timezone_not_guessed(tmp_path):
    payload = observed_weather_payload()
    station = payload["summary"]["weather"]["observed"]["stations"][0]
    station.update(business_timezone=None, daily_state="TIME_ZONE_UNKNOWN",
                   state="NO_PROVABLE_OBSERVATIONS")
    station["channels"] = [station["channels"][1]]
    path = tmp_path / "unknown-env-zone.pdf"
    render_report(payload, path)
    result = text(path)
    assert "当地时区未知，本版未分日统计" in result
    assert "2026-10-29T00:00:00Z" in result
    assert "没有可证明归属的环境采样" in result
    del payload["summary"]["weather"]["observed"]
    payload["summary"]["weather"]["observed_state"] = "NO_CONFIGURED_SOURCE"
    old = tmp_path / "old-weather.pdf"
    render_report(payload, old)
    assert "本版未收录基地环境实测" in text(old)
    assert "未配置气象站来源" not in text(old)


def test_chinese_summary_sources_and_all_applicable_results(tmp_path):
    payload = sample_payload()
    before = copy.deepcopy(payload)
    path = tmp_path / "asset-without-extension"
    render_report(payload, path)
    result = text(path)
    for term in ["养殖报告", "本地合成公司", "海湾基地", "34号塘", "北京时间",
                 "123.4500", "未检出", "标准对照", "已核标准甲", "已核标准乙",
                 "第二条不符合", "资料观察", "production-1", "revision-2", "合成测试资料"]:
        assert term in result
    assert payload["sources_sha256"] in result
    assert payload["pdf_sha256"] not in result
    assert payload == before
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_unknown_quantities_not_zero_and_failed_narrative_keeps_program(tmp_path):
    payload = sample_payload()
    payload["summary"]["production"] = {"feeding_kg": "0"}
    payload["narrative"] = {"state": "FAILED", "items": [], "reason": "综合解读暂未完成。"}
    path = tmp_path / "unknown.pdf"
    render_report(payload, path)
    result = text(path)
    assert "未提供" in result and "综合解读暂未完成" in result
    assert "系统正式版" in result and "0" in result


def test_text_is_escaped_not_parsed_as_links_or_local_images(tmp_path, monkeypatch):
    from reportlab.platypus.paraparser import ParaParser

    def forbidden(*args, **kwargs):
        pytest.fail("用户文本不能变成图片或链接")
    monkeypatch.setattr(ParaParser, "start_img", forbidden)
    monkeypatch.setattr(ParaParser, "start_link", forbidden)
    payload = sample_payload()
    payload["title"] = '<img src="file:///private/no-file">检测资料'
    payload["narrative"]["items"][0]["text"] = '<link href="https://outside.invalid">原文</link>'
    path = tmp_path / "escaped.pdf"
    render_report(payload, path)
    assert "file:///private/no-file" in text(path)
    assert not any(page.get("/Annots") for page in PdfReader(path).pages)


def test_long_tables_and_single_long_cell_split_across_pages(tmp_path):
    payload = sample_payload()
    payload["summary"]["monitoring"]["standard_comparisons"] = [
        {"label": "溶氧项目" + str(i), "standard_number": "已核水体标准",
         "standard_version": 1, "clause_page": i + 1, "outcome": "INSUFFICIENT",
         "reason": "缺少可确认的采样适用条件。" * (140 if i == 3 else 2)}
        for i in range(80)
    ]
    path = tmp_path / "long.pdf"
    render_report(payload, path)
    pages = PdfReader(path).pages
    assert len(pages) >= 4
    result = "\n".join(page.extract_text() for page in pages)
    assert "溶氧项目79" in result
    assert all("合成测试资料" in page.extract_text() for page in pages)
    assert all("第 " + str(i) + " 页" in page.extract_text() for i, page in enumerate(pages, 1))


def test_monitoring_keeps_probes_positions_and_unknown_coverage_separate(tmp_path):
    payload = sample_payload()
    common = {"label": "溶氧", "unit": "mg/L", "valid_count": 4,
              "maximum": "5.70", "mean": "3.10", "coverage_state": "UNKNOWN",
              "coverage_seconds": None, "max_gap_seconds": None,
              "point_id": "point", "channel_id": "channel", "daily": [
                  {"date": "2026-10-01", "sample_count": 4, "minimum": "1.20",
                   "maximum": "5.70", "mean": "3.10", "periods": [
                       {"name": "夜间", "sample_count": 2, "minimum": "1.20",
                        "maximum": "2.30", "mean": "1.75"}]}]}
    payload["summary"]["monitoring"]["channels"] = [
        {**common, "position_version": 1, "minimum": "1.20"},
        {**common, "position_version": 2, "minimum": "0.90"},
    ]
    path = tmp_path / "probes.pdf"
    render_report(payload, path)
    result = text(path)
    assert "位置第 1 版" in result and "位置第 2 版" in result
    assert "1.20" in result and "0.90" in result and "夜间" in result
    assert "连续采样记录跨度：未能确认" in result and "80%" not in result


def test_existing_version_never_overwritten_and_deterministic_bytes(tmp_path):
    payload = sample_payload()
    first, second = tmp_path / "first", tmp_path / "second"
    render_report(payload, first)
    original = first.read_bytes()
    with pytest.raises(FileExistsError):
        render_report(payload, first)
    assert first.read_bytes() == original
    render_report(payload, second)
    assert hashlib.sha256(second.read_bytes()).digest() == hashlib.sha256(original).digest()


def test_failed_render_removes_only_new_partial_file(tmp_path, monkeypatch):
    from huahai_iot_farm import quality_report_pdf

    def broken(*args, **kwargs):
        raise RuntimeError("本地合成渲染失败")
    monkeypatch.setattr(quality_report_pdf.SimpleDocTemplate, "build", broken)
    path = tmp_path / "partial"
    with pytest.raises(RuntimeError):
        render_report(sample_payload(), path)
    assert not path.exists()


@pytest.mark.parametrize("change", [{"version": 0}, {"status": "DRAFT"},
                                     {"sources_sha256": "unknown"}, {"test_only": "true"}])
def test_incomplete_identity_or_state_refused_before_file_creation(tmp_path, change):
    path = tmp_path / "invalid"
    with pytest.raises(ValueError):
        render_report({**sample_payload(), **change}, path)
    assert not path.exists()


def test_real_data_does_not_get_synthetic_mark(tmp_path):
    payload = sample_payload()
    payload["test_only"] = False
    path = tmp_path / "real.pdf"
    render_report(payload, path)
    assert "合成测试资料" not in text(path)


def test_long_standard_table_starts_in_remaining_page_space(tmp_path):
    payload = sample_payload()
    payload["summary"]["monitoring"]["standard_comparisons"] = [
        {"label": "水体项目" + str(i), "standard_number": "已核标准",
         "standard_version": 1, "clause_page": i + 1, "outcome": "INSUFFICIENT",
         "reason": "采样适用条件不足，暂不能判断。"}
        for i in range(18)
    ]
    path = tmp_path / "pagination.pdf"
    render_report(payload, path)
    pages = [page.extract_text() for page in PdfReader(path).pages]
    narrative_page = next(page for page in pages if "综合解读" in page)
    assert "标准对照" in narrative_page and "水体项目0" in narrative_page


@pytest.mark.parametrize("reason_repeats", [5, 140])
def test_section_heading_stays_with_first_table_data_without_keeping_whole_table(
    tmp_path, reason_repeats
):
    payload = sample_payload()
    payload["narrative"]["items"] = [
        {"title": "资料解读" + str(i),
         "text": "本区间仅代表系统已记录资料，不代表未记录时段的实际水质。",
         "evidence_ids": []}
        for i in range(8)
    ]
    payload["summary"]["monitoring"]["standard_comparisons"] = [
        {"label": "首条水体项目", "standard_number": "已核标准",
         "standard_version": 1, "clause_page": 1, "outcome": "INSUFFICIENT",
         "reason": "采样适用条件不足，暂不能判断。" * reason_repeats},
    ]
    before = copy.deepcopy(payload)
    path = tmp_path / "heading-with-first-data.pdf"
    render_report(payload, path)
    pages = [page.extract_text() for page in PdfReader(path).pages]
    heading_page = next(page for page in pages if "标准对照" in page)
    assert "首条水体项目" in heading_page
    assert payload == before


def test_saved_weather_and_frozen_alert_positions_are_not_live_measurement(tmp_path):
    payload = sample_payload()
    payload["summary"]["weather"] = {
        "state": "SAVED_FORECAST", "station_count": 1, "forecast_batches": 2,
        "forecast_points": 24, "invalid_fields": 1, "temperature_min_c": None,
        "temperature_max_c": "31.20", "basis": "已保存预报数值范围，不代表实际发生天气",
        "observed_state": "NOT_AGGREGATED", "issues": [
            {"code": "MISSING", "message": "部分预报字段缺失。"}],
    }
    payload["summary"]["alerts"] = {"count": 1, "items": [
        {"event_id": "event", "unit_id": "pond", "base_name": "发生时基地",
         "unit_name": "发生时9号塘", "title": "溶氧过低", "severity": "CRITICAL",
         "triggered_at": "2026-10-10T00:00:00Z", "recovered_at": None,
         "rule_version": 3, "duration_state": "UNPROVEN", "duration_seconds": 777},
    ]}
    path = tmp_path / "weather-alerts.pdf"
    render_report(payload, path)
    result = text(path)
    for item in ["天气背景", "已保存预报数值范围，不代表实际发生天气", "31.20", "未知",
                 "气象站实测尚未合并", "部分预报字段缺失", "发生时基地", "发生时9号塘",
                 "溶氧过低", "未记录恢复", "持续依据未确认"]:
        assert "".join(item.split()) in "".join(result.split())
    assert "777秒" not in "".join(result.split())


def test_alert_measures_are_printed_as_chinese_labels_not_codes(tmp_path):
    from huahai_iot_farm.models import MEASURE_LABELS

    payload = sample_payload()
    base = {"unit_id": "pond", "base_name": "基地", "unit_name": "1号塘", "title": "溶解氧预警",
            "severity": "CRITICAL", "triggered_at": "2026-10-10T00:00:00Z", "recovered_at": None,
            "duration_state": "OPEN", "handling": "HANDLED", "handled_by_name": "王师傅"}
    codes = list(MEASURE_LABELS)
    payload["summary"]["alerts"] = {"count": 2, "items": [
        {**base, "event_id": "new", "measures": codes[:4], "measure_labels": [MEASURE_LABELS[c] for c in codes[:4]]},
        {**base, "event_id": "old", "measures": codes[4:]},  # 旧版本报告只有代码，渲染时也要转成中文
    ]}
    path = tmp_path / "measures.pdf"
    render_report(payload, path)
    result = "".join(text(path).split())
    for label in MEASURE_LABELS.values():
        assert label in result, label
    for code in codes:
        assert code not in result, code


def test_inventory_flow_and_context_do_not_claim_balance_or_batch_allocation(tmp_path):
    payload = sample_payload()
    payload["summary"]["production"]["statistics_scope"] = "POND_CONTEXT_NOT_BATCH_ALLOCATION"
    payload["summary"]["inventory"] = {
        "company_direct_issue_kg": "100.000", "base_direct_issue_kg": "50.50",
        "allocated_kg": "30.0", "returned_kg": "10.0", "current_unused_kg": None,
        "basis": "期间流水，不作为库存余额。",
    }
    payload["summary"]["context"] = {
        "stages": {"state": "HAS_REFERENCES", "changes": 4, "date_only_changes": 1,
                   "later_recorded_changes": 2, "unknown_standard_changes": 1,
                   "basis": "保留实际日期精度，不把仅日期补成零点。"},
        "baselines": {"versions": 3, "reconfirm_required": 1, "unknown": 1,
                      "reference_only": 1, "basis": "引用已保存版本，不重新产生历史预警。"},
        "private_basis": "原始基线值不属于公开报告汇总",
    }
    path = tmp_path / "context.pdf"
    render_report(payload, path)
    result = "".join(text(path).split())
    for value in ["共同养殖资料，未分摊到本批次", "期间流水，不作为库存余额", "100.000", "50.50",
                  "期末未用量", "本报告未汇集", "需要重新确认", "不重新产生历史预警"]:
        assert value in result
    assert "原始基线值不属于公开报告汇总" not in result


def test_sample_precision_scope_and_recorded_batch_status_remain_frozen(tmp_path):
    payload = sample_payload()
    payload["scope"].update(batch_code="原批次甲", batch_status="COMPLETED",
                            batch_lifecycle_issue_state="CLOSURE_CONFLICT")
    payload["summary"]["monitoring"]["valid_samples"] = 0
    lab = payload["summary"]["lab"]
    lab["failed_sample_results"] = 1
    lab["documents"] = [{"document_id": "lab-1", "document_version": 2,
                         "title": "机构报告甲", "institution": "检测机构甲",
                         "report_number": "机构-19", "sample_number": "样本-1",
                         "sample_matrix": "鱼肉", "species_name": "已检测鱼种",
                         "date_precision": "DATE_ONLY", "sampled_at": None,
                         "sample_date": "2026-10-09", "sampling_timezone": "Asia/Shanghai",
                         "scope_note": "仅代表送检样本，不代表整批。"}]
    lab["results"][0].update(outcome="INSUFFICIENT", reason="不能代表整批。",
                             sample_outcome="FAIL", sample_reason="样本超出已核上限。",
                             subject_scope="POND_CONTEXT_SAMPLE",
                             scope_note="仅代表送检样本，不代表整批。")
    payload["summary"]["limitations"] = [{"code": "COMPARISON_NOT_IMPLEMENTED",
                                          "message": "本版未作上期对比。"}]
    original = copy.deepcopy(payload)
    path = tmp_path / "sample-scope.pdf"
    render_report(payload, path)
    result = text(path)
    for value in ["检测样本", "2026-10-09", "机构-19", "样本-1", "已检测鱼种",
                  "仅代表送检样本，不代表整批", "样本超出已核上限", "结束依据冲突",
                  "已记投喂", "检测样本中有 1 项", "本报告未汇集有效采样", "报告方法"]:
        assert value in result
    assert "2026-10-09 00:00" not in result
    assert payload == original


def test_no_data_narrative_uses_saved_summary_references_only(tmp_path):
    payload = sample_payload()
    payload["narrative"] = {"state": "NO_DATA", "items": [],
                            "reason": "缺少核心数据，未调用模型。",
                            "evidence": [{"id": "photos", "label": "已记录照片数",
                                          "value": "3", "unit": "张"}]}
    original = copy.deepcopy(payload)
    path = tmp_path / "no-data.pdf"
    render_report(payload, path)
    result = text(path)
    assert "缺少核心数据，未调用模型" in result
    assert "综合解读汇总引用" in result and "已记录照片数" in result and "3 张" in result
    assert payload == original


def test_standard_font_fallback_preserves_micro_units_and_escapes_all_user_text(tmp_path):
    payload = sample_payload()
    symbols = "µg/kg；μg/kg；℃；≤；≥；m³；mg·L⁻¹"
    payload["title"] = '<font name="outside">单位字形</font>'
    payload["summary"]["lab"]["results"] = [{"name": "单位字形", "raw_result": symbols,
                                              "unit": "µg/kg", "outcome": "INSUFFICIENT",
                                              "reason": "仅验字形。", "comparisons": []}]
    payload["narrative"]["items"][0]["text"] = symbols
    original = copy.deepcopy(payload)
    path = tmp_path / "unit-glyphs.pdf"
    render_report(payload, path)
    reader = PdfReader(path)
    visible = "".join(page.extract_text() for page in reader.pages).replace(" ", "")
    for symbol in ["µg/kg", "μg/kg", "℃", "≤", "≥", "m³", "mg·L"]:
        assert symbol in visible
    assert '<fontname="outside">' in visible
    fonts = [font.get_object().get("/BaseFont", "") for page in reader.pages
             for font in page["/Resources"]["/Font"].get_object().values()]
    assert "/Helvetica" in fonts
    assert payload == original


def test_time_to_is_statistics_boundary_not_later_data_cutoff(tmp_path):
    payload = sample_payload()
    payload.update(date_from="2026-10-29", date_to="2026-10-29",
                   time_to="2026-10-29T06:17:14.123456Z",
                   data_cutoff_at="2026-10-30T06:17:14.654321Z")
    before = copy.deepcopy(payload)
    path = tmp_path / "partial-day.pdf"
    render_report(payload, path)
    result = text(path)
    assert "记录统计至：2026-10-29 14:17:14 / 北京时间" in result
    assert "资料截止：2026-10-30 14:17:14" in result
    assert "2026-10-29T06:17:14.123456Z" in result
    assert payload == before


def test_frozen_measurement_and_standard_units_separate_legacy_unknown_no_conversion(tmp_path, monkeypatch):
    from huahai_iot_farm import quality_report_pdf as module
    tables = []
    real_table = module.LongTable
    def capture(data, *args, **kwargs):
        tables.append([[cell.getPlainText() for cell in row] for row in data])
        return real_table(data, *args, **kwargs)
    monkeypatch.setattr(module, "LongTable", capture)
    payload = sample_payload()
    base = {"standard_number": "单位不一致条款", "standard_version": 1,
            "clause_page": 1, "outcome": "INSUFFICIENT", "reason": "单位未完整对应",
            "value": "8", "unit": "µg/kg", "lower": None, "upper": "5",
            "standard_unit": "mg/kg"}
    payload["summary"]["lab"]["results"][0].update(raw_result="8 µg/kg", unit="µg/kg",
                                                  comparisons=[base, {**base,
                                                  "standard_number": "旧版条款",
                                                  "standard_unit": None}])
    payload["summary"]["monitoring"]["standard_comparisons"] = [{
        **base, "label": "溶氧", "value": None, "minimum": "4.2", "maximum": "8.0",
        "unit": "mg/L", "standard_unit": "mg/L", "lower": "5", "upper": "8"}]
    before = copy.deepcopy(payload)
    path = tmp_path / "frozen-comparison-units.pdf"
    render_report(payload, path)
    result = text(path).replace("\n", "")
    normalized = "".join(result.split())
    for value in ["8 µg/kg", "不高于 5 mg/kg", "条款单位未记录", "最低 4.2 mg/L",
                  "最高 8.0 mg/L", "不低于 5", "不高于 8 mg/L"]:
        assert "".join(value.split()) in normalized
    raw_table = next(table for table in tables if "机构原文" in table[0])
    assert raw_table[1][1] == "8 µg/kg" and raw_table[1][2] == "µg/kg"
    assert payload == before
