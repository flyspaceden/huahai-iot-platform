from datetime import UTC, datetime, timedelta
from uuid import uuid4

from test_quality_report_lab import document, standards

from huahai_iot_farm import quality_report_facts as facts


class FactsTx:
    def __init__(self, report, documents=(), alerts=()):
        self.org = str(uuid4())
        self.report = report
        self.documents = list(documents)
        self.alerts = list(alerts)

    def one(self, sql, params=()):
        assert "quality_report_point_context" in sql
        return {
            "value": {
                "point_changes": [],
                "stage_versions": [],
                "baseline_versions": [],
                "protection_versions": [],
                "species_standard_versions": [],
            }
        }

    def all(self, sql, params=()):
        sql = " ".join(sql.split())
        unit = self.report["unit_ids"][0]
        if "to_jsonb(s)" in sql:
            return [
                {
                    "unit_id": unit,
                    "station_id": "station",
                    "name": "34号塘",
                    "station_source_type": "DEVICE",
                    "station_data_truth": None,
                }
            ]
        if "SELECT DISTINCT u.station_id" in sql:
            return [{"station_id": "station", "name": "基地"}]
        if "array_agg(DISTINCT u.unit_id" in sql:
            return [
                {
                    "station_id": "station",
                    "name": "基地",
                    "target_unit_ids": [unit],
                    "business_timezone": "America/New_York",
                    "timezone_version": 8,
                }
            ]
        if "AS intakes" in sql:
            return [
                {
                    "record_id": "record",
                    "revision_id": "revision",
                    "event_type": "STOCK",
                    "occurred_at": self.report["time_from"],
                    "intakes": [
                        {
                            "batch_id": self.report["batch_id"],
                            "intake_id": "intake",
                            "cycle_id": "cycle",
                            "unit_id": unit,
                            "arrival_at": self.report["time_from"],
                            "species_id": "species",
                        }
                    ],
                    "edges": [],
                }
            ]
        if "FROM farm.unit_cycles WHERE" in sql:
            return [
                {
                    "unit_id": unit,
                    "cycle_id": "cycle",
                    "state": "CLOSED",
                    "opened_at": self.report["time_from"],
                    "closed_at": self.report["time_to"] - timedelta(microseconds=1),
                }
            ]
        if "FROM farm.production_events" in sql:
            return []
        if "FROM farm.lab_documents" in sql:
            return self.documents
        if "FROM farm.report_standard_versions" in sql:
            return [{"payload": value} for value in standards()]
        if "FROM farm.pond_alert_events" in sql:
            return self.alerts
        if any(
            name in sql
            for name in [
                "farm.record_discrepancies",
                "farm.photo_records",
                "quality_report_channel_rows",
                "farm.inventory_line_versions",
                "farm.material_allocations",
                "farm.alert_weather_source_versions",
                "farm.alert_weather_batches",
            ]
        ):
            return []
        raise AssertionError(sql)


def report(kind="POND_PERIOD"):
    return {
        "report_type": kind,
        "batch_id": "batch" if kind == "BATCH" else None,
        "unit_id": "pond" if kind == "POND_PERIOD" else None,
        "unit_ids": ["pond"],
        "date_from": "2026-10-28",
        "date_to": "2026-10-28",
        "time_zone": "Asia/Shanghai",
        "time_from": datetime(2026, 10, 27, 16, tzinfo=UTC),
        "time_to": datetime(2026, 10, 28, 16, tzinfo=UTC),
    }


def run(tmp_path, report, doc=None, alerts=()):
    if doc:
        doc["payload"]["unit_ids"] = ["pond"]
        doc.update(asset_id="asset", sha256="a" * 64, byte_size=10, content_type="application/pdf")
    return facts.extract(
        FactsTx(report, [doc] if doc else [], alerts),
        report,
        {"job_id": uuid4(), "lease_token": uuid4(), "data_cutoff_at": datetime(2026, 10, 30, tzinfo=UTC)},
        tmp_path,
    )


def test_full_facts_same_instant_is_same_sample_day_and_standard(tmp_path):
    for index, at in enumerate(["2026-10-27T16:30:00Z", "2026-10-28T00:30:00+08:00"]):
        folder = tmp_path / str(index)
        folder.mkdir()
        summary = run(folder, report(), document(at=at))["summary"]
        assert summary["lab"]["documents"][0]["sampling_day_local"] == "2026-10-28"
        assert summary["lab"]["results"][0]["outcome"] == "FAIL"
        assert any(item["code"] == "SAMPLE_RESULTS_FAILED" for item in summary["issues"])


def test_full_facts_post_culture_declared_batch_lab_is_included_without_extending_period(tmp_path):
    value = report("BATCH")
    end = value["time_to"]
    summary = run(tmp_path, value, document(batch="batch", at="2026-10-29T00:30:00+08:00"))["summary"]
    assert summary["lab"]["documents_count"] == 1 and summary["lab"]["available_results"] == 1
    assert summary["lab"]["documents"][0]["sampling_period_relation"] == "AFTER_CULTURE_PERIOD"
    assert "结批后补充检测" in summary["lab"]["documents"][0]["scope_note"] and value["time_to"] == end


def test_full_facts_does_not_pull_postperiod_pond_sample_into_old_period(tmp_path):
    value = run(tmp_path, report(), document(at="2026-10-29T00:30:00+08:00"))
    assert value["summary"]["lab"]["documents_count"] == 0


def test_full_facts_excludes_event_test_marker_with_real_current_station_and_keeps_forecast(tmp_path):
    row = {
        "unit_id": "pond",
        "triggered_at": "2026-10-28T01:00:00Z",
        "recovered_at": None,
        "source_type": "DEVICE",
        "test_only": False,
        "title": "低氧",
        "event_id": "field",
    }
    value = run(
        tmp_path,
        report(),
        alerts=[
            row,
            {**row, "event_id": "drill", "test_only": True},
            {**row, "event_id": "forecast", "source_type": "WEATHER_FORECAST"},
        ],
    )
    assert value["summary"]["test_only"] is False
    assert (
        value["summary"]["alerts"]["count"] == 2 and value["summary"]["alerts"]["excluded_test_alerts"] == 1
    )
    assert value["summary"]["alerts"]["forecast_count"] == 1
    assert value["basis"]["excluded_test_alerts"][0]["event_id"] == "drill"
    assert all(item["event_id"] != "drill" for item in value["summary"]["alerts"]["items"])
    assert (
        next(item for item in value["summary"]["alerts"]["items"] if item["event_id"] == "forecast")[
            "input_kind"
        ]
        == "FORECAST"
    )


def test_method_limitations_are_not_data_issue_count_or_model_focus(tmp_path):
    value = run(tmp_path, report())
    assert any(item["code"] == "COMPARISON_NOT_IMPLEMENTED" for item in value["summary"]["limitations"])
    assert all(item["code"] != "COMPARISON_NOT_IMPLEMENTED" for item in value["summary"]["issues"])
    assert any(item["code"] == "NO_VALID_SAMPLES" for item in value["summary"]["issues"])


def test_full_facts_freezes_environment_archive_without_replacing_pond_water_samples(tmp_path):
    value = report()

    class EnvironmentTx(FactsTx):
        def all(self, query, params=()):
            if "WITH periods" in query:
                return [
                    {
                        "snapshot": {"station_id": "station", "version": 1, "observed_point_ids": ["p"]},
                        "valid_from": value["time_from"],
                        "valid_until": value["time_to"],
                    }
                ]
            if "quality_report_weather_rows" in query:
                return [
                    {
                        "event_id": "environment-sample",
                        "observed_at_ms": int(value["time_from"].timestamp() * 1000),
                        "received_at": value["time_from"],
                        "frozen": {
                            "metric_code": 41107,
                            "unit": "ppm",
                            "value": "600",
                            "quality": "GOOD",
                            "calibration_state": "NOT_APPLICABLE",
                            "source_type": "DEVICE",
                            "point_id": "p",
                            "channel_id": "co2",
                            "asset_id": "a",
                            "gateway_id": "g",
                        },
                        "source_context": {"station_id": "station", "source_version": 1},
                        "provenance": {"resolution_state": "RESOLVED", "business_station_id": "station"},
                    }
                ]
            return super().all(query, params)

    result = facts.extract(
        EnvironmentTx(value),
        value,
        {"job_id": uuid4(), "lease_token": uuid4(), "data_cutoff_at": datetime(2026, 10, 30, tzinfo=UTC)},
        tmp_path,
    )
    assert result["summary"]["monitoring"]["valid_samples"] == 0
    assert any(item["code"] == "NO_VALID_SAMPLES" for item in result["summary"]["issues"])
    assert result["summary"]["weather"]["observed"]["valid_samples"] == 1
    assert result["summary"]["weather"]["observed"]["stations"][0]["business_timezone"] == "Asia/Shanghai"
    archive = result["weather_observed_archive"]
    import hashlib

    assert archive["sha256"] == hashlib.sha256((tmp_path / archive["file"]).read_bytes()).hexdigest()
    assert result["basis"]["weather"]["observed"]["content_sha256"]


def test_pond_related_batch_document_is_background_not_proven_pond_sampling(tmp_path):
    summary = run(tmp_path, report(), document(batch="other-batch"))["summary"]
    assert summary["lab"]["documents"][0]["subject_scope"] == "BATCH_CONTEXT_SAMPLE"
    assert summary["lab"]["results"][0]["outcome"] == "INSUFFICIENT"
    assert summary["lab"]["results"][0]["sample_outcome"] == "FAIL"
    assert "未证明采自本塘" in summary["lab"]["results"][0]["scope_note"]


def test_future_declared_batch_document_keeps_original_but_not_occurred_compliance(tmp_path):
    summary = run(tmp_path, report("BATCH"), document(batch="batch", at="2027-01-01T00:00:00+08:00"))[
        "summary"
    ]
    assert summary["lab"]["documents_count"] == 1
    assert summary["lab"]["documents"][0]["sample_time_state"] == "FUTURE_REFERENCE"
    assert summary["lab"]["results"][0]["outcome"] == "INSUFFICIENT"
    assert summary["lab"]["results"][0]["sample_outcome"] == "INSUFFICIENT"
    assert summary["lab"]["available_results"] == 0
