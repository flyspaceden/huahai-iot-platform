from copy import deepcopy
from datetime import UTC, datetime

import pytest

from huahai_iot_farm import quality_report_lab as lab
from huahai_iot_farm.quality_report_analysis import partition_alerts


def report(kind="POND_PERIOD"):
    return {
        "report_type": kind,
        "batch_id": "batch" if kind == "BATCH" else None,
        "time_zone": "Asia/Shanghai",
        "time_from": datetime(2026, 10, 27, 16, tzinfo=UTC),
        "time_to": datetime(2026, 10, 28, 16, tzinfo=UTC),
    }


def document(value="10", batch=None, at="2026-10-27T16:30:00Z"):
    return {
        "document_id": "doc",
        "version": 1,
        "payload": {
            "title": "合成检测资料",
            "unit_id": None if batch else "pond",
            "batch_id": batch,
            "sample": {
                "institution": "合成机构",
                "report_number": "报告甲",
                "sample_number": "样本甲",
                "sample_matrix": "鱼体",
                "species_name": "甲鱼",
                "sampled_at": at,
                "sample_date": None,
            },
            "results": [
                {
                    "name": "合成项目",
                    "qualifier": "VALUE",
                    "value": value,
                    "raw_result": value,
                    "unit": "mg/kg",
                    "method": "方法甲",
                    "analyte_form": "形态甲",
                    "lod": "0",
                    "loq": "0",
                    "page": 1,
                }
            ],
        },
    }


def standards():
    clause = {
        "name": "合成项目",
        "matrix": "鱼体",
        "species_name": "甲鱼",
        "unit": "mg/kg",
        "method": "方法甲",
        "analyte_form": "形态甲",
        "lower": "0",
        "upper": "20",
        "verified": True,
        "page": 1,
    }
    return [
        {
            "standard_id": "s",
            "version": 1,
            "title": "合成旧标",
            "number": "合成一",
            "version_label": "合成旧版",
            "official_url": "https://publisher.example.org/only-synthetic",
            "category": "PRODUCT",
            "status": "VERIFIED",
            "effective_from": "2020-01-01",
            "effective_until": "2026-10-27",
            "clauses": [clause],
        },
        {
            "standard_id": "s",
            "version": 2,
            "title": "合成新标",
            "number": "合成二",
            "version_label": "合成新版",
            "official_url": "https://publisher.example.org/only-synthetic",
            "category": "PRODUCT",
            "status": "VERIFIED",
            "effective_from": "2026-10-28",
            "effective_until": None,
            "clauses": [{**clause, "upper": "5"}],
        },
    ]


def test_same_instant_offsets_use_same_frozen_base_day_on_standard_change():
    values = []
    for at in ["2026-10-27T16:30:00Z", "2026-10-28T00:30:00+08:00"]:
        doc = document(at=at)
        before = deepcopy(doc)
        value = lab.summarize([doc], report(), standards())
        assert value["documents"][0]["sampling_day_local"] == "2026-10-28"
        assert value["documents"][0]["sampled_at"] == at and doc == before
        values.append(value["results"][0]["sample_outcome"])
    assert values == ["FAIL", "FAIL"]


def test_date_only_preserved_unknown_zone_never_uses_utc_fallback():
    sample = {"sample_date": "2026-10-28", "sampled_at": None}
    assert lab.sample_day(sample, None) == "2026-10-28"
    assert sample["sampled_at"] is None
    assert lab.sample_day({"sampled_at": "2026-10-27T16:30:00Z"}, "unknown-zone") is None


@pytest.mark.parametrize("value,expected", [("1", "PASS"), ("10", "FAIL")])
def test_pond_background_sample_never_becomes_original_batch_compliance(value, expected):
    result = lab.summarize([document(value)], report("BATCH"), standards())["results"][0]
    assert result["outcome"] == "INSUFFICIENT" and result["sample_outcome"] == expected
    assert result["comparisons"][0]["outcome"] == expected
    assert result["scope_note"] == "塘级样本，未证明覆盖本批次"


def test_explicit_batch_result_is_still_only_its_declared_sample():
    result = lab.summarize([document(batch="batch")], report("BATCH"), standards())
    assert result["results"][0]["sample_outcome"] == "FAIL"
    assert result["failed_sample_results"] == 1 and result["failed_documents"] == 1
    assert result["documents"][0]["sample_number"] == "样本甲"
    assert "不保证整批" in result["documents"][0]["scope_note"]


def test_after_harvest_sample_has_own_axis_without_changing_culture_bounds():
    value = report("BATCH")
    before = deepcopy(value)
    doc = document(batch="batch", at="2026-10-29T00:30:00+08:00")
    result = lab.summarize([doc], value, standards())
    assert result["documents"][0]["sampling_period_relation"] == "AFTER_CULTURE_PERIOD"
    assert "结批后补充检测" in result["documents"][0]["scope_note"] and value == before


def test_event_test_marker_is_authoritative_even_if_current_base_is_real():
    rows = [
        {"event_id": "field", "test_only": False, "source_type": "DEVICE"},
        {"event_id": "forecast", "test_only": False, "source_type": "WEATHER_FORECAST"},
        {"event_id": "drill", "test_only": True, "source_type": "DEVICE"},
        {"event_id": "generator", "test_only": False, "source_type": "TEST_GENERATOR"},
    ]
    before = deepcopy(rows)
    kept, excluded = partition_alerts(rows)
    assert {r["event_id"] for r in kept} == {"field", "forecast"}
    assert {r["event_id"] for r in excluded} == {"drill", "generator"} and rows == before
