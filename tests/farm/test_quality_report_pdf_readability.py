from copy import deepcopy

from test_quality_report_comparison_pdf import comparison_payload, text

from huahai_iot_farm.quality_report_pdf import render_report


def payload():
    value = comparison_payload()
    value["template_version"] = "quality-report-template-v8"
    value["narrative"] = {"state": "NOT_CONFIGURED", "reason": "综合解读未配置，程序分析已保留",
                          "items": [], "evidence": [{"id": "feed", "label": "重复解读事实", "value": "100"}]}
    value["evidence"] += [
        {"id": "lab:doc:3", "kind": "LAB", "label": "机构检测原件引用", "source_id": "doc",
         "source_version": 3, "revision_id": None},
        {"id": "reference:lab:doc:2", "kind": "LAB", "label": "机构检测原件引用", "source_id": "doc",
         "source_version": 2, "revision_id": None},
        {"id": "reference:feed", "kind": "AGGREGATE", "label": "汇总引用不能冒充原始资料",
         "source_id": "reference:feed", "revision_id": None},
    ]
    return value


def test_new_layout_prints_real_lab_version_and_period_without_redundant_aggregate_source_rows(tmp_path):
    value = payload()
    before = deepcopy(value)
    target = tmp_path / "concise.pdf"
    render_report(value, target)
    result = text(target).replace("\n", "")
    assert "资料第 3 版" in result and "资料第 2 版" in result and "对比期 / 机构检测原件引用" in result
    assert "重复解读事实" not in result and "汇总引用不能冒充原始资料" not in result
    assert "日期时区：北京时间" in result
    common_note = value["summary"]["comparison"]["production"][2]["notes"][0]["message"]
    assert result.count(common_note) == 1
    assert value == before


def test_old_comparison_layout_keeps_historical_payload_rendering_policy(tmp_path):
    value = payload()
    value["template_version"] = "quality-report-template-v7"
    target = tmp_path / "old.pdf"
    render_report(value, target)
    result = text(target).replace("\n", "")
    assert "日期时区标识：Asia/Shanghai" in result
    assert "重复解读事实" in result and "汇总引用不能冒充原始资料" in result


def test_two_samples_of_one_original_have_individual_result_labels(tmp_path):
    value = payload()
    base_doc = {"title": "同一检测原件", "institution": None, "report_number": None,
                "sample_matrix": "鱼体", "species_name": "草鱼", "sampled_at": None,
                "sample_date": "2026-10-29", "date_precision": "DATE_ONLY", "scope_note": "仅所列样本"}
    base_result = value["summary"]["lab"]["results"][0]
    value["summary"]["lab"]["documents"] = [
        {**base_doc, "sample_id": sid, "sample_number": number, "document_id": "same", "document_version": 3}
        for sid, number in [("a", "S01"), ("b", "S02")]
    ]
    value["summary"]["lab"]["results"] = [
        {**base_result, "sample_id": sid, "document_id": "same", "document_version": 3}
        for sid in ("a", "b")
    ]
    target = tmp_path / "samples.pdf"
    render_report(value, target)
    result = text(target).replace("\n", "")
    assert "样本：S01" in result and "样本：S02" in result
