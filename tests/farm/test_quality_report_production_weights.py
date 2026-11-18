"""重量报告链路：仅合成记录与内存任务，不读取数据库或请求供应商。"""

from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from pypdf import PdfReader
from test_quality_report_pdf import sample_payload
from test_quality_report_worker import Store, evidence, service_for

from huahai_iot_farm import quality_report_worker as worker
from huahai_iot_farm.quality_report_analysis import (
    ENGINE_VERSION,
    PRODUCTION_WEIGHT_FIELDS,
    production_summary,
    production_weight_text,
)
from huahai_iot_farm.quality_report_comparison import _production
from huahai_iot_farm.quality_report_pdf import render_report


def record(kind, weight=None, count=None, *, basis="ACTUAL"):
    return {
        "event_type": kind,
        "review_state": "PENDING",
        "lines": [
            {
                "direction": "IN" if kind in {"STOCK", "SUPPLEMENT"} else "OUT",
                "weight_kg": weight,
                "count_value": count,
                "measurement_basis": basis,
            },
        ],
    }


def twelve_records():
    rows = [record("STOCK", count="1000"), record("MORTALITY", count="4", basis="ESTIMATED")]
    rows += [
        record("HARVEST", weight=value, basis="ESTIMATED" if value == "3" else "ACTUAL")
        for value in ("3", "7", "5")
    ]
    for value in ("20", "35"):
        rows.append(record("FEED") | {"feeds": [{"quantity_kg": value}]})
    rows += [record("TRANSFER", "5"), record("TRANSFER", "5")]
    rows[-1]["lines"][0]["direction"] = "IN"
    rows += [record("OBSERVATION"), record("OBSERVATION"), record("CLOSE_CYCLE")]
    return rows


def test_report_goal_15kg_55feed_4deaths_12records_keeps_unknown_count_and_input():
    rows = twelve_records()
    before = deepcopy(rows)
    result = production_summary(rows)
    assert ENGINE_VERSION == "quality-report-analysis-v7"
    assert result["records"] == 12 and result["feeding_kg"] == "55"
    assert result["stock_count"] == "1000" and result["mortality_count"] == "4"
    assert result["harvest_count"] is None
    assert (
        result["harvest_weight_kg"],
        result["harvest_known_weight_kg"],
        result["harvest_missing_weight_lines"],
    ) == ("15", "15", 0)
    assert result["transfer_in_weight_kg"] == result["transfer_out_weight_kg"] == "5"
    assert result["estimated_records"] == 2 and result["unreviewed_records"] == 12
    assert rows == before


@pytest.mark.parametrize(
    "kind,prefix",
    [("STOCK", "stock"), ("SUPPLEMENT", "supplement"), ("MORTALITY", "mortality"), ("HARVEST", "harvest")],
)
@pytest.mark.parametrize(
    "weights,total,known,missing",
    [
        (["3", "7", "5"], "15", "15", 0),
        (["3", None, "7"], None, "10", 1),
        (["0", None], None, "0", 1),
        ([None, ""], None, None, 2),
        (["NaN", "Infinity"], None, None, 2),
        (["0"], "0", "0", 0),
        ([], None, None, 0),
    ],
)
def test_weight_dimensions_do_not_guess_missing_or_count(kind, prefix, weights, total, known, missing):
    result = production_summary([record(kind, value) for value in weights])
    assert (
        result[prefix + "_weight_kg"],
        result[prefix + "_known_weight_kg"],
        result[prefix + "_missing_weight_lines"],
    ) == (total, known, missing)
    assert result[prefix + "_count"] == (None if weights else "0")
    if not weights:
        assert (
            production_weight_text(result, prefix + "_weight_kg", prefix + "_missing_weight_lines")
            == "本期无此类作业记录"
        )


def test_decimal_precision_and_supplement_remain_separate_from_original_stock():
    rows = [record("STOCK", "1", "100"), record("SUPPLEMENT", "2", "20"), record("SUPPLEMENT", None, "5")]
    result = production_summary(rows)
    assert result["stock_count"] == "100" and result["supplement_count"] == "25"
    assert result["stock_weight_kg"] == "1" and result["supplement_weight_kg"] is None
    assert result["supplement_known_weight_kg"] == "2" and result["supplement_missing_weight_lines"] == 1
    exact = production_summary(
        [
            record("HARVEST", value)
            for value in [
                "123456789012345678.123456789012345678",
                "0.000000000000000001",
            ]
        ]
    )
    assert exact["harvest_weight_kg"] == "123456789012345678.123456789012345679"


@pytest.mark.parametrize("kind", ["POND_PERIOD", "BATCH"])
def test_fact_extractor_passes_projected_weights_into_period_and_batch_reports(tmp_path, kind):
    from test_quality_report_fact_boundaries import FactsTx, report

    from huahai_iot_farm import quality_report_facts as facts

    target = report(kind)
    rows = twelve_records()
    for index, row in enumerate(rows):
        row.update(
            record_id="record-" + str(index),
            revision_id="revision-" + str(index),
            occurred_at=target["time_from"],
            received_at=target["time_to"],
            business_date=target["date_from"],
            review_requirement="REQUIRED",
            payload_hash="a" * 64,
        )
        for line in row["lines"]:
            line.update(unit_id=target["unit_ids"][0], cycle_id="cycle")

    class ProjectedTx(FactsTx):
        def all(self, sql, params=()):
            if "FROM farm.production_events" in sql and "AS intakes" not in sql:
                assert "jsonb_build_object('weight_kg',l.weight_kg::text)" in sql
                return deepcopy(rows)
            return super().all(sql, params)

    result = facts.extract(
        ProjectedTx(target),
        target,
        {"job_id": "new-weight-job", "lease_token": "new-weight-lease", "data_cutoff_at": target["time_to"]},
        tmp_path,
    )
    production = result["summary"]["production"]
    assert production["records"] == 12 and production["feeding_kg"] == "55"
    assert production["mortality_count"] == "4" and production["harvest_count"] is None
    assert production["harvest_weight_kg"] == production["harvest_known_weight_kg"] == "15"
    assert production["statistics_scope"] == (
        "POND_CONTEXT_NOT_BATCH_ALLOCATION" if kind == "BATCH" else "POND_PERIOD"
    )


def test_weight_evidence_preserves_partial_uncertainty_and_legacy_absence():
    value = evidence()
    value["summary"]["production"] = production_summary(twelve_records())
    facts = {row["id"]: row for row in worker.evidence_input(value)}
    assert facts["production:harvest_weight_kg"]["value"] == "15"
    assert facts["production:harvest_weight_kg"]["unit"] == "公斤"
    assert facts["production:harvest_count"]["status"] == "UNKNOWN"
    partial = production_summary([record("HARVEST", "3"), record("HARVEST")])
    value["summary"]["production"] = partial
    row = next(row for row in worker.evidence_input(value) if row["id"] == "production:harvest_weight_kg")
    assert row["status"] == "UNKNOWN" and "总量未知" in row["value"] and "已记小计 3" in row["value"]
    assert "1 条未记录重量" in row["value"]
    assert not any(row["id"] == "production:harvest_weight_kg" for row in worker.evidence_input(evidence()))


def test_comparison_uses_only_complete_weight_and_keeps_unknown_or_old_versions():
    current = production_summary([record("HARVEST", value) for value in ("3", "7", "5")])
    reference = production_summary([record("HARVEST", "5")])
    row = next(row for row in _production(current, reference) if row["field"] == "harvest_weight_kg")
    assert row["state"] == "RECORDED_ONLY" and row["difference"] == "10" and row["unit"] == "公斤"
    partial = production_summary([record("HARVEST", "3"), record("HARVEST")])
    for compared in (
        reference,
        {key: value for key, value in reference.items() if "harvest_" not in key or key == "harvest_count"},
    ):
        row = next(row for row in _production(partial, compared) if row["field"] == "harvest_weight_kg")
        assert row["state"] == "UNKNOWN" and row["current"] is None and row["difference"] is None
        assert "已记小计 3" in row["notes"][0]["message"]
    assert "本版未统计" in row["notes"][0]["message"]


def test_new_formal_generation_carries_weight_and_v7_without_reissuing_model(monkeypatch, tmp_path):
    row = {
        "automatic": True,
        "lease_token": "token",
        "attempts": 1,
        "data_cutoff_at": datetime(2026, 11, 8, tzinfo=UTC),
        "llm_attempted_at": None,
        "llm_result": None,
    }
    tx = Store(row)
    original = tx.one
    tx.one = lambda sql, params=(): {"value": 1} if "coalesce(max(version)" in sql else original(sql, params)
    value = evidence()
    value["summary"]["production"] = production_summary(twelve_records())
    value.update(
        data_cutoff_at=row["data_cutoff_at"], scope={}, content_sha256="a" * 64, basis={}, evidence=[]
    )
    value["summary"]["test_only"] = True
    report = {
        "report_id": "new-weight-report",
        "title": "本地合成重量报告",
        "date_from": "2026-11-01",
        "date_to": "2026-11-07",
        "time_from": "2026-10-31T16:00:00Z",
        "time_to": "2026-11-07T16:00:00Z",
        "time_zone": "Asia/Shanghai",
    }
    prepared = {"job": row, "report": report, "snapshot": value, "existing_version": None}
    monkeypatch.setattr(worker, "claim", lambda *a: row)
    monkeypatch.setattr(worker, "_freeze", lambda *a: None)
    monkeypatch.setattr(worker, "_prepare", lambda *a, **k: deepcopy(prepared))
    monkeypatch.setattr(worker, "renew", lambda *a: None)
    from huahai_iot_farm import quality_report_pdf

    monkeypatch.setattr(
        quality_report_pdf, "render_report", lambda data, path: path.write_bytes(b"%PDF-local-synthetic")
    )
    published, calls = [], []
    monkeypatch.setattr(worker, "_finish", lambda tx, prepared, payload, *a: published.append(payload) or 1)

    def analyze(items):
        assert row["llm_attempted_at"] is not None
        calls.append(items)
        return {"items": []}

    service = service_for(tx, SimpleNamespace(analyze=analyze))
    service.private_storage_root = tmp_path
    assert worker.run_once(service, "worker", "org", raise_errors=True)["status"] == "SUCCEEDED"
    assert (
        published[0]["status"] == "FORMAL" and published[0]["engine_version"] == "quality-report-analysis-v7"
    )
    assert published[0]["summary"]["production"]["harvest_weight_kg"] == "15"
    worker._interpret(service, "worker", "org", row, value, None)
    assert len(calls) == 1


def test_pdf_shows_complete_and_partial_weight_without_mutating_old_payload(tmp_path):
    payload = sample_payload()
    payload["summary"]["production"] = production_summary(twelve_records())
    before = deepcopy(payload)
    file = tmp_path / "weights.pdf"
    render_report(payload, file)
    result = "".join("".join(page.extract_text() for page in PdfReader(file).pages).split())
    assert "已记捕捞重量（公斤）15" in result and "捕捞登记数量未知" in result
    assert payload == before
    old = sample_payload()
    render_report(old, tmp_path / "old-payload-new-local-copy.pdf")
    result = "".join(
        page.extract_text() for page in PdfReader(tmp_path / "old-payload-new-local-copy.pdf").pages
    )
    assert "本版未统计" in result and "harvest_weight_kg" not in old["summary"]["production"]
    assert len(PRODUCTION_WEIGHT_FIELDS) == 4
