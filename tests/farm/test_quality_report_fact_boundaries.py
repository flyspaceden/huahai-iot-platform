from datetime import UTC, datetime, timedelta
from decimal import Decimal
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
        if "FROM farm.alerts a" in sql:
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


def test_quality_report_lists_period_alerts(tmp_path):
    """报告依据 = 期间预警清单：指标、阈值、峰值、持续、处理措施与处理人；只列与塘归属区间重叠的。"""
    row = {
        "event_id": "field",
        "unit_id": "pond",
        "kind": "WATER",
        "metric_code": 41206,
        "severity": "CRITICAL",
        "condition": "RECOVERED",
        "handling": "HANDLED",
        "triggered_at": datetime(2026, 10, 28, 1, 0, tzinfo=UTC),
        "recovered_at": datetime(2026, 10, 28, 1, 40, tzinfo=UTC),
        "closed_at": None,
        "closed_reason": None,
        "peak_value": Decimal("2.5"),
        "last_value": Decimal("3.1"),
        "threshold_text": "低于 3 mg/L",
        "claimed_at": None,
        "handled_at": datetime(2026, 10, 28, 1, 20, tzinfo=UTC),
        "handled_by_name": "王师傅",
        "measures": ["AERATOR_ON", "STOP_FEED"],
        "handle_note": "已处理",
        "unit_name": "1号塘",
        "base_name": "测试基地",
    }
    outside = {**row, "event_id": "before", "recovered_at": datetime(2026, 9, 1, tzinfo=UTC),
               "triggered_at": datetime(2026, 8, 31, tzinfo=UTC)}
    device = {**row, "event_id": "dev", "kind": "DEVICE", "metric_code": None, "severity": "WARNING",
              "condition": "ACTIVE", "handling": "NONE", "recovered_at": None, "peak_value": None,
              "handled_by_name": None, "measures": None, "threshold_text": "超过 30 分钟没有数据"}
    value = run(tmp_path, report(), alerts=[row, outside, device])
    alerts = value["summary"]["alerts"]
    assert alerts["count"] == 2 and alerts["excluded_test_alerts"] == 0 and alerts["forecast_count"] == 0
    first = next(item for item in alerts["items"] if item["event_id"] == "field")
    assert first["metric_name"] and first["threshold_text"] == "低于 3 mg/L" and first["peak_value"] == "2.5"
    assert first["measures"] == ["AERATOR_ON", "STOP_FEED"] and first["handled_by_name"] == "王师傅"
    assert first["measure_labels"] == ["开增氧机", "停止投喂"]
    assert first["handling"] == "HANDLED" and first["end_kind"] == "RECOVERED"
    assert first["duration_state"] == "RECORDED_INTERVAL" and first["duration_seconds"] == 2400
    assert "rule_version" not in first
    second = next(item for item in alerts["items"] if item["event_id"] == "dev")
    assert second["title"] == "设备离线" and second["duration_state"] == "OPEN"
    assert {a["event_id"] for a in value["basis"]["alerts"]} == {"field", "dev"}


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
