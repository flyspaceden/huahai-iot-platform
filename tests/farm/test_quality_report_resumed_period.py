from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_quality_report_fact_boundaries import FactsTx
from test_quality_report_fact_boundaries import report as facts_report
from test_quality_report_lab import document

from huahai_iot_farm import quality_report_facts as facts
from huahai_iot_farm import quality_report_models as models
from huahai_iot_farm import quality_reports as reports
from huahai_iot_farm.repository import FarmError


def scope_fixture(monkeypatch, state="ACTIVE", formal=True):
    batch, unit, later_unit, report_id = [uuid4() for _ in range(4)]
    start = datetime(2026, 10, 1, tzinfo=UTC)
    end = start + timedelta(days=3, microseconds=1)
    frozen = {
        "time_from": start.isoformat(),
        "time_to": end.isoformat(),
        "date_from": "2026-10-01",
        "date_to": "2026-10-04",
        "time_zone": "Asia/Shanghai",
    }
    source_rows = [
        {
            "record_id": uuid4(),
            "revision_id": uuid4(),
            "event_type": "STOCK",
            "occurred_at": start,
            "intakes": [{"batch_id": batch, "cycle_id": "first", "unit_id": unit}],
            "edges": [],
        },
        {
            "record_id": uuid4(),
            "revision_id": uuid4(),
            "event_type": "TRANSFER",
            "occurred_at": end + timedelta(hours=1),
            "intakes": [],
            "edges": [{"from_cycle_id": "first", "to_cycle_id": "later", "unit_id": later_unit}],
        },
    ]

    class Tx:
        org = uuid4()

        def one(self, sql, params=()):
            if "SELECT report_id FROM farm.quality_reports" in sql:
                return {"report_id": report_id}
            if "JOIN farm.quality_reports r" in sql:
                return {"unit_ids": [unit], "payload": deepcopy(frozen)} if formal else None
            if "SELECT business_timezone" in sql:
                return {"business_timezone": "America/New_York"}
            if "max(c.closed_at)" in sql:
                return {"closed_at": end + timedelta(days=3)}
            raise AssertionError(sql)

    monkeypatch.setattr(
        reports,
        "batch_units",
        lambda *args, **kwargs: (
            {"status": state, "batch_code": "本地批次", "station_id": "base"},
            [unit, later_unit],
        ),
    )
    monkeypatch.setattr(facts, "current_sources", lambda tx: deepcopy(source_rows))
    monkeypatch.setattr(reports, "unit_scope", lambda *args, **kwargs: None)
    body = models.ReportCreate(client_command_id=uuid4(), report_type="BATCH", batch_id=batch)
    return Tx(), body, start, end, unit, later_unit


def test_resumed_report_keeps_original_interval_zone_and_ignores_later_destinations(monkeypatch):
    tx, body, start, end, unit, later = scope_fixture(monkeypatch)
    value = reports.resolve_scope(tx, body, now=end + timedelta(days=20))
    assert value["time_from"] == start and value["time_to"] == end
    assert value["time_zone"] == "Asia/Shanghai" and value["unit_ids"] == [unit]
    assert later not in value["unit_ids"]


def test_recompleted_batch_gets_new_full_interval_and_destinations(monkeypatch):
    tx, body, start, end, unit, later = scope_fixture(monkeypatch, state="COMPLETED")
    value = reports.resolve_scope(tx, body)
    assert value["time_from"] == start and value["time_to"] == end + timedelta(days=3, microseconds=1)
    assert set(value["unit_ids"]) == {unit, later}


def test_misclosed_without_issued_report_waits_for_first_real_completion(monkeypatch):
    tx, body, *_ = scope_fixture(monkeypatch, formal=False)
    with pytest.raises(FarmError) as error:
        reports.resolve_scope(tx, body)
    assert error.value.code == "DEPENDENCY_NOT_READY" and "结批后" in error.value.message


def test_period_materials_include_old_reference_corrections_not_new_outside_materials(tmp_path):
    value = facts_report("BATCH")
    value.update(period_correction_only=True, period_reference_sources={"LAB": ["old"], "PHOTO": []})
    old = document(batch="batch", at="2026-10-29T00:30:00+08:00")
    old.update(
        document_id="old", asset_id="old-asset", sha256="a" * 64, byte_size=10, content_type="application/pdf"
    )
    new = deepcopy(old)
    new["document_id"] = "new"
    unknown = deepcopy(old)
    unknown["document_id"] = "unknown"
    unknown["payload"]["sample"]["sampled_at"] = None
    within = deepcopy(old)
    within["document_id"] = "within"
    within["payload"]["sample"]["sampled_at"] = "2026-10-28T08:30:00+08:00"
    for item in [old, new, unknown, within]:
        item["payload"]["unit_ids"] = ["pond"]
    result = facts.extract(
        FactsTx(value, [old, new, unknown, within]),
        value,
        {"job_id": uuid4(), "lease_token": uuid4(), "data_cutoff_at": datetime(2026, 10, 30, tzinfo=UTC)},
        tmp_path,
    )
    docs = result["summary"]["lab"]["documents"]
    assert {row["document_id"] for row in docs} == {"old", "within"}
    prior = next(row for row in docs if row["document_id"] == "old")
    assert prior["sampling_period_relation"] == "AFTER_REPORT_WINDOW" and "仍在养" in prior["scope_note"]
    before_result = next(row for row in result["summary"]["lab"]["results"] if row["document_id"] == "old")
    assert before_result["outcome"] == "INSUFFICIENT" and before_result["sample_outcome"] == "FAIL"


def test_new_later_lineage_does_not_change_period_report_content(tmp_path):
    value = facts_report("BATCH")
    value.update(period_correction_only=True)
    tx = FactsTx(value)
    first = tmp_path / "first"
    first.mkdir()
    baseline = facts.extract(
        tx,
        value,
        {"job_id": uuid4(), "lease_token": uuid4(), "data_cutoff_at": datetime(2026, 10, 30, tzinfo=UTC)},
        first,
    )
    original = tx.all

    def with_later(sql, params=()):
        rows = original(sql, params)
        if "AS intakes" in sql:
            rows += [
                {
                    "record_id": "late-record",
                    "revision_id": "late-revision",
                    "event_type": "TRANSFER",
                    "occurred_at": value["time_to"] + timedelta(hours=1),
                    "intakes": [],
                    "edges": [{"from_cycle_id": "cycle", "to_cycle_id": "later", "unit_id": "new-pond"}],
                }
            ]
        return rows

    tx.all = with_later
    last = tmp_path / "last"
    last.mkdir()
    latest = facts.extract(
        tx,
        value,
        {"job_id": uuid4(), "lease_token": uuid4(), "data_cutoff_at": datetime(2026, 10, 31, tzinfo=UTC)},
        last,
    )
    assert latest["content_sha256"] == baseline["content_sha256"]
    assert all(row["unit_id"] != "new-pond" for row in latest["basis"]["lineage"])


def test_moved_old_materials_keep_only_reference_index_not_current_statistics(tmp_path):
    value = facts_report("BATCH")
    value.update(
        period_correction_only=True,
        period_reference_sources={"LAB": ["old"], "PHOTO": ["picture"]},
        period_reference_evidence=[
            {"id": "lab:old:1", "kind": "LAB", "source_id": "old", "source_version": 1, "revision_id": None},
            {"id": "photo:picture", "kind": "PHOTO", "source_id": "picture", "revision_id": "old-revision"},
        ],
    )
    moved = document(batch=None, at="2026-10-29T00:30:00+08:00")
    moved.update(
        document_id="old", asset_id="asset", sha256="a" * 64, byte_size=10, content_type="application/pdf"
    )
    moved["payload"]["unit_ids"] = ["pond"]
    result = facts.extract(
        FactsTx(value, [moved]),
        value,
        {"job_id": uuid4(), "lease_token": uuid4(), "data_cutoff_at": datetime(2026, 10, 30, tzinfo=UTC)},
        tmp_path,
    )
    assert result["summary"]["photos"]["count"] == 0 and result["summary"]["lab"]["documents_count"] == 0
    kept = [row for row in result["evidence"] if row.get("reference_only")]
    assert {row["source_id"] for row in kept} == {"old", "picture"}
    assert all("不计原区间统计" in row["label"] for row in kept)
    assert next(row for row in kept if row["kind"] == "LAB")["source_version"] == 1
    assert not any("sample" in row or "value" in row or "asset_id" in row for row in kept)


def test_date_only_partial_day_sample_does_not_prove_original_period_quality(tmp_path):
    value = facts_report("BATCH")
    value.update(period_correction_only=True, time_to=datetime(2026, 10, 28, 6, tzinfo=UTC))
    doc = document(value="1", batch="batch", at=None)
    doc["payload"]["sample"].update(sample_date="2026-10-28")
    doc["payload"]["unit_ids"] = ["pond"]
    doc.update(asset_id="asset", sha256="a" * 64, byte_size=10, content_type="application/pdf")
    result = facts.extract(
        FactsTx(value, [doc]),
        value,
        {"job_id": uuid4(), "lease_token": uuid4(), "data_cutoff_at": datetime(2026, 10, 30, tzinfo=UTC)},
        tmp_path,
    )
    compared = result["summary"]["lab"]["results"][0]
    assert compared["sample_outcome"] == "PASS" and compared["outcome"] == "INSUFFICIENT"
    assert "不足以证明" in compared["reason"]
