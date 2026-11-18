from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from test_quality_report_fact_boundaries import FactsTx
from test_quality_report_fact_boundaries import report as facts_report
from test_quality_report_pdf import sample_payload, text

from huahai_iot_farm import quality_report_facts as facts
from huahai_iot_farm import quality_report_worker as worker
from huahai_iot_farm.quality_report_pdf import render_report

COOP_LABELS = {
    "unit": "鸡舍",
    "units": "各鸡舍",
    "species": "品种",
    "stock": "进栏",
    "supplement": "补栏",
    "harvest": "出栏",
    "monitoring": "环境监测",
    "monitoring_subject": "环境状况",
    "whole_unit": "整舍",
    "count_unit": "只",
}


def test_new_coop_batch_pdf_uses_frozen_labels_and_keeps_values_and_old_pdf(tmp_path):
    payload = sample_payload()
    payload["scope"].update(batch_code="鸡舍批次", unit_names=["第一鸡舍"])
    payload["summary"]["production"].update(
        records=7,
        stock_count="100",
        mortality_count="5",
        harvest_count="95",
        feeding_kg="25",
        unreviewed_records=7,
        statistics_scope="POND_CONTEXT_NOT_BATCH_ALLOCATION",
    )
    payload["summary"]["monitoring"].update(valid_samples=0)
    old = tmp_path / "v1.pdf"
    render_report(payload, old)
    old_bytes = old.read_bytes()
    payload["summary"]["business_labels"] = deepcopy(COOP_LABELS)
    payload["version"] += 1
    frozen = deepcopy(payload)
    new = tmp_path / "v2.pdf"
    render_report(payload, new)
    content = text(new).replace("\n", "")
    for term in ["鸡舍 / 批次", "已记进栏数量（只）", "出栏登记数量（只）", "环境状况", "100", "95", "25"]:
        assert term in content
    assert "捕捞登记数量" not in content and "不能判断水质" not in content
    assert old.read_bytes() == old_bytes and "捕捞登记数量" in text(old)
    assert payload == frozen


def test_coop_facts_freeze_authoritative_type_and_unit_without_changing_statistics(tmp_path):
    value = facts_report("BATCH")
    value["batch_quantity_unit"] = "只"

    class CoopTx(FactsTx):
        def all(self, sql, params=()):
            rows = super().all(sql, params)
            if "to_jsonb(s)" in sql:
                return [{**row, "unit_type": "COOP", "name": "名字叫鱼塘也不能猜类型"} for row in rows]
            return rows

    snapshot = facts.extract(
        CoopTx(value),
        value,
        {"job_id": uuid4(), "lease_token": uuid4(), "data_cutoff_at": datetime(2026, 10, 30, tzinfo=UTC)},
        tmp_path,
    )
    assert snapshot["summary"]["business_labels"] == COOP_LABELS
    assert snapshot["basis"]["business_labels"] == COOP_LABELS
    assert snapshot["summary"]["production"]["records"] == 0
    assert snapshot["summary"]["production"]["feeding_kg"] == "0"
    assert (
        next(row for row in snapshot["summary"]["issues"] if row["code"] == "NO_VALID_SAMPLES")["message"]
        == "暂无有效现场采样，不能评价环境状况"
    )


def test_llm_evidence_uses_same_frozen_words_and_quantity_unit_without_guessing():
    payload = sample_payload()
    payload["summary"]["business_labels"] = deepcopy(COOP_LABELS)
    payload["summary"]["production"].update(harvest_count="95", stock_count="100")
    rows = {row["id"]: row for row in worker.evidence_input(payload)}
    assert rows["production:harvest_count"]["label"] == "区间已记出栏数量"
    assert rows["production:stock_count"]["label"] == "区间已记进栏数量"
    assert rows["production:harvest_count"]["value"] == "95"
    assert rows["production:harvest_count"]["unit"] == "只"


@pytest.mark.parametrize(
    "types,expected",
    [
        (["POND"], "塘口"),
        (["COOP"], "鸡舍"),
        (["BARN"], "畜舍"),
        (["COOP", "POND"], "养殖单元"),
        ([None], "养殖单元"),
    ],
)
def test_unit_words_only_follow_authoritative_unit_type(types, expected):
    from huahai_iot_farm.quality_report_labels import business_labels

    labels = business_labels(
        {"report_type": "BATCH", "batch_quantity_unit": "只"},
        [{"unit_type": kind, "name": "鸡舍鱼塘"} for kind in types],
    )
    assert labels["unit"] == expected and labels["count_unit"] == "只"
    assert business_labels({"report_type": "POND_PERIOD"}, [{"unit_type": "POND"}]) is None


def test_worker_freezes_catalog_quantity_and_type_not_unit_name(monkeypatch, tmp_path):
    cutoff = datetime(2026, 10, 30, tzinfo=UTC)
    report = {"report_type": "BATCH", "report_id": "report", "unit_ids": ["coop"], "batch_id": "batch"}

    class ReadOnly:
        org = "company"

        def one(self, sql, params=()):
            if "SELECT b.batch_code" in sql:
                assert "s.quantity_unit" in sql
                return {
                    "batch_code": "批次",
                    "status": "COMPLETED",
                    "lifecycle_issue_state": "NONE",
                    "species_name": "鸡",
                    "quantity_unit": "只",
                }
            return {"name": "公司"} if "iot.organizations" in sql else None

        def all(self, sql, params=()):
            assert "u.unit_type" in sql
            return [{"unit_id": "coop", "unit_type": "COOP", "name": "名字叫塘", "base_name": "基地"}]

    monkeypatch.setattr(
        worker, "authorize", lambda *args, **kwargs: ({"data_cutoff_at": cutoff}, dict(report))
    )

    def extract(_tx, current, *_args, **_kwargs):
        assert current["batch_quantity_unit"] == "只"
        return {"content_sha256": "a" * 64, "summary": {"business_labels": deepcopy(COOP_LABELS)}}

    monkeypatch.setattr(worker.facts, "extract", extract)
    snapshot = worker._prepare(ReadOnly(), {}, tmp_path)["snapshot"]
    assert snapshot["scope"]["unit_types"] == ["COOP"]
    assert snapshot["scope"]["quantity_unit"] == "只"
    assert snapshot["summary"]["business_labels"] == COOP_LABELS


@pytest.mark.parametrize("arbitrary_reason", [False, True])
def test_coop_lab_only_syncs_reason_copied_from_its_program_scope_note(
    monkeypatch, tmp_path, arbitrary_reason
):
    from test_quality_report_lab import document

    value = facts_report("BATCH")
    value["batch_quantity_unit"] = "只"
    doc = document()
    doc.update(asset_id="asset", sha256="a" * 64, byte_size=10, content_type="application/pdf")
    doc["payload"]["unit_ids"] = value["unit_ids"]
    doc["payload"]["sample"]["institution"] = "塘级样本机构原文"
    before = deepcopy(doc)
    prior = {}
    summarize = facts.lab_analysis.summarize

    def captured(*args, **kwargs):
        summary = summarize(*args, **kwargs)
        item = summary["results"][0]
        if arbitrary_reason:
            item["reason"] = "机构原文：" + item["scope_note"]
        prior.update(deepcopy(item))
        return summary

    monkeypatch.setattr(facts.lab_analysis, "summarize", captured)

    class CoopTx(FactsTx):
        def all(self, sql, params=()):
            rows = super().all(sql, params)
            return [{**row, "unit_type": "COOP"} for row in rows] if "to_jsonb(s)" in sql else rows

    snapshot = facts.extract(
        CoopTx(value, [doc]),
        value,
        {"job_id": uuid4(), "lease_token": uuid4(), "data_cutoff_at": datetime(2026, 10, 30, tzinfo=UTC)},
        tmp_path,
    )
    result = snapshot["summary"]["lab"]["results"][0]
    assert result["scope_note"].startswith("鸡舍样本")
    assert result["reason"] == (prior["reason"] if arbitrary_reason else result["scope_note"])
    for field in ["outcome", "sample_outcome", "sample_reason", "value", "raw_result", "comparisons"]:
        assert result[field] == prior[field]
    assert doc == before and snapshot["basis"]["lab"][0]["payload"] == before["payload"]
