import gzip
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from huahai_iot_farm.quality_report_weather import extract
from huahai_iot_farm.repository import FarmError


def tx(rows, observed=False):
    start = datetime(2026, 10, 20, tzinfo=UTC)

    def all_rows(query, params):
        if "SELECT DISTINCT" in query:
            assert params == ("org", ["unit"])
            return [{"station_id": "base", "name": "合成基地"}]
        if "WITH versioned AS" in query:
            assert "updated_at<%s AND next_at>%s" in query
            assert "to_jsonb(v)-'next_at'" in query
            assert params[-2:] == (start + timedelta(days=1), start)
            return [
                {
                    "source": {
                        "station_id": "base",
                        "version": 1,
                        "updated_at": start - timedelta(days=1),
                        "observed_point_ids": ["point"] if observed else [],
                    }
                }
            ]
        assert "b.received_at<=%s AND b.issued_at<=%s" in query
        assert params == (
            "org",
            ["base"],
            start + timedelta(days=3),
            start + timedelta(days=3),
            start + timedelta(days=1),
            start + timedelta(days=1),
            start,
        )
        return rows

    return SimpleNamespace(org="org", all=all_rows)


def batch():
    return {
        "batch_id": "b1",
        "station_id": "base",
        "issued_at": "2026-10-19T12:00:00Z",
        "received_at": "2026-10-19T12:01:00Z",
        "payload": {
            "items": [
                {"valid_at": "2026-10-19T23:00:00Z", "temperature_c": "99"},
                {"valid_at": "2026-10-20T00:00:00Z", "temperature_c": "20"},
                {"valid_at": "2026-10-20T01:00:00Z", "temperature_c": "26"},
                {"valid_at": "2026-10-21T00:00:00Z", "temperature_c": "80"},
            ]
        },
    }


def run(tmp_path, rows, name="weather.gz", observed=False):
    start = datetime(2026, 10, 20, tzinfo=UTC)
    return extract(
        tx(rows, observed),
        ["unit"],
        start,
        start + timedelta(days=1),
        start + timedelta(days=3),
        archive_path=tmp_path / name,
    )


def test_historical_only_range_and_private_complete_archive(tmp_path):
    result = run(tmp_path, [batch()])
    assert result["summary"]["forecast_points"] == 2
    assert result["summary"]["temperature_min_c"] == "20"
    assert result["summary"]["temperature_max_c"] == "26"
    assert "不代表实际" in result["summary"]["basis"]
    rows = [json.loads(line) for line in gzip.decompress((tmp_path / "weather.gz").read_bytes()).splitlines()]
    assert rows[-1]["value"] == batch()
    assert (tmp_path / "weather.gz").stat().st_mode & 0o777 == 0o600


def test_archive_name_does_not_change_content_identity(tmp_path):
    first = run(tmp_path, [batch()], "first.gz")
    second = run(tmp_path, [batch()], "second.gz")
    assert first["basis"] == second["basis"]
    assert first["archive"]["sha256"] == second["archive"]["sha256"]
    assert "file" not in first["basis"]


def test_report_keeps_regional_reference_in_visible_basis_and_frozen_source(tmp_path):
    proof = {"basis": "REGIONAL_REFERENCE", "source": "平冈区域参考", "accuracy_m": 1000}
    transaction = tx([{**batch(), "source_version_snapshot": {"location_proof": proof}}])
    original = transaction.all

    def all_rows(query, params):
        rows = original(query, params)
        if "WITH versioned AS" in query:
            rows[0]["source"]["location_proof"] = proof
        return rows

    transaction.all = all_rows
    start = datetime(2026, 10, 20, tzinfo=UTC)
    path = tmp_path / "regional.gz"
    result = extract(transaction, ["unit"], start, start + timedelta(days=1),
                     start + timedelta(days=3), archive_path=path)
    assert "区域参考位置" in result["summary"]["basis"]
    assert result["summary"]["regional_reference_station_ids"] == ["base"]
    rows = [json.loads(line) for line in gzip.decompress(path.read_bytes()).splitlines()]
    proof = rows[0]["value"]["location_proof"]
    assert proof["basis"] == "REGIONAL_REFERENCE" and proof["source"] == "平冈区域参考"


def test_no_forecast_does_not_invent_weather_and_observed_gap_is_explicit(tmp_path):
    result = run(tmp_path, [], observed=True)
    assert result["summary"]["state"] == "NO_SAVED_FORECAST"
    assert result["summary"]["temperature_min_c"] is None
    assert result["summary"]["observed_state"] == "NOT_AGGREGATED"
    assert result["summary"]["issues"][0]["code"] == "WEATHER_OBSERVED_NOT_AGGREGATED"


def test_existing_archive_never_overwritten(tmp_path):
    run(tmp_path, [batch()])
    before = (tmp_path / "weather.gz").read_bytes()
    with pytest.raises(FileExistsError):
        run(tmp_path, [])
    assert (tmp_path / "weather.gz").read_bytes() == before


def test_unreadable_saved_payload_is_archived_and_marked_not_invented(tmp_path):
    row = {**batch(), "payload": "资料不可解析"}
    result = run(tmp_path, [row])
    assert result["summary"]["forecast_points"] == 0
    assert result["summary"]["temperature_min_c"] is None
    assert result["summary"]["invalid_fields"] == 1
    assert result["summary"]["issues"][0]["code"] == "WEATHER_FORECAST_FIELDS_MISSING"


def test_frozen_report_scope_is_required_before_creating_any_observed_archive(tmp_path):
    start = datetime(2026, 10, 20, tzinfo=UTC)
    with pytest.raises(FarmError, match="冻结范围"):
        extract(
            tx([]),
            ["unit"],
            start,
            start + timedelta(days=1),
            start + timedelta(days=3),
            archive_path=tmp_path / "forecast.gz",
            report={"unit_ids": ["different"]},
            job={"data_cutoff_at": start + timedelta(days=3)},
            observed_archive_path=tmp_path / "observed.gz",
        )
    assert list(tmp_path.iterdir()) == []


def test_forecast_and_full_environment_samples_are_frozen_separately(tmp_path):
    start = datetime(2026, 10, 20, tzinfo=UTC)
    parent = tx([batch()], observed=True)

    def combined(query, params):
        if "array_agg(DISTINCT u.unit_id" in query:
            return [
                {
                    "station_id": "base",
                    "name": "合成基地",
                    "target_unit_ids": ["unit"],
                    "business_timezone": "America/New_York",
                    "timezone_version": 99,
                }
            ]
        if "WITH periods" in query:
            return [
                {
                    "snapshot": {"station_id": "base", "version": 1, "observed_point_ids": ["point"]},
                    "valid_from": start,
                    "valid_until": start + timedelta(days=1),
                }
            ]
        if "quality_report_weather_rows" in query:
            return [
                {
                    "event_id": "co2",
                    "observed_at_ms": int(start.timestamp() * 1000),
                    "received_at": start,
                    "frozen": {
                        "metric_code": 41107,
                        "unit": "ppm",
                        "value": "400",
                        "source_type": "DEVICE",
                        "quality": "GOOD",
                        "calibration_state": "NOT_APPLICABLE",
                        "gateway_id": "gateway",
                        "point_id": "point",
                        "asset_id": "asset",
                        "channel_id": "co2",
                        "metric_source_family": "OTHER",
                        "rule_sources": [],
                    },
                    "source_context": {"station_id": "base", "source_version": 1},
                    "provenance": {"resolution_state": "RESOLVED", "business_station_id": "base"},
                }
            ]
        return parent.all(query, params)

    report = {
        "unit_ids": ["unit"],
        "time_from": start,
        "time_to": start + timedelta(days=1),
        "time_zone": "Asia/Shanghai",
    }
    job = {"job_id": "job", "lease_token": "token", "data_cutoff_at": start + timedelta(days=3)}
    result = extract(
        SimpleNamespace(org="org", all=combined),
        ["unit"],
        start,
        start + timedelta(days=1),
        start + timedelta(days=3),
        archive_path=tmp_path / "forecast.gz",
        report=report,
        job=job,
        observed_archive_path=tmp_path / "observed.gz",
    )
    assert result["summary"]["temperature_min_c"] == "20"
    assert result["summary"]["observed_state"] == "AVAILABLE"
    observed = result["summary"]["observed"]
    assert observed["valid_samples"] == 1 and observed["stations"][0]["channels"][0]["mean"] == "400"
    assert observed["stations"][0]["channels"][0]["unit"] == "ppm"
    assert result["archive"]["file"] == "forecast.gz" and result["observed_archive"]["file"] == "observed.gz"
    assert result["archive"]["sha256"] != result["observed_archive"]["sha256"]
    assert result["basis"]["observed"]["version"] == "configured-environment-observed-v2"
    assert any(item["kind"] == "WEATHER_OBSERVED" for item in result["evidence"])
    assert all(item["code"] != "WEATHER_OBSERVED_NOT_AGGREGATED" for item in result["summary"]["issues"])


def test_partial_22_hours_and_provider_missing_fields_survive_report_pdf_and_llm(tmp_path):
    from copy import deepcopy

    from test_quality_report_pdf import sample_payload, text

    from huahai_iot_farm.quality_report_pdf import render_report
    from huahai_iot_farm.quality_report_worker import evidence_input

    row = batch()
    start = datetime(2026, 10, 20, tzinfo=UTC)
    row['payload'] = {'state': 'PARTIAL', 'horizon_hours': 24,
        'coverage': {'available_points': 22, 'requested_hours': 24, 'has_gaps': False, 'complete': False},
        'missing_fields': ['pressure_hpa', 'rainfall_mm', 'wind_speed_ms', 'humidity_pct'],
        'items': [{'valid_at': (start + timedelta(hours=i)).isoformat(), 'temperature_c': '20'}
                  for i in range(22)]}
    original = deepcopy(row)
    result = run(tmp_path, [row])
    summary = result['summary']
    assert (summary['forecast_points'], summary['invalid_fields'], summary['forecast_partial_batches']) == (
        22, 0, 1,
    )
    assert summary['forecast_missing_fields'] == sorted(row['payload']['missing_fields'])
    assert summary['forecast_coverage_unknown_batches'] == 0
    messages = [item['message'] for item in summary['issues']]
    assert any('部分时段' in item and '24／48小时' in item for item in messages)
    assert any(all(label in item for label in ['气压', '降水量', '风速', '湿度', '未补零'])
               for item in messages)
    payload = sample_payload()
    payload['summary']['weather'] = summary
    payload['summary']['issues'] = summary['issues']
    facts = evidence_input({'summary': payload['summary']})
    assert all(any(item['value'] == message for item in facts) for message in messages)
    path = tmp_path / 'partial-weather.pdf'
    render_report(payload, path)
    document = text(path)
    assert '不代表完整24／48小时预报' in document and '未补零或推算' in document
    assert row == original
    archived = [json.loads(line) for line in gzip.decompress(
        (tmp_path / 'weather.gz').read_bytes()).splitlines()]
    assert archived[-1]['value']['payload'] == original['payload']
    assert result['basis']['version'] == 'saved-weather-v2'


@pytest.mark.parametrize('metadata,partial,unknown', [
    ({}, 0, 1),
    ({'state': 'AVAILABLE'}, 0, 1),
    ({'state': 'AVAILABLE', 'coverage': {'complete': False}}, 1, 0),
    ({'state': 'AVAILABLE', 'coverage': {'complete': True, 'has_gaps': True}}, 1, 0),
    ({'state': 'AVAILABLE', 'coverage': {'complete': True, 'has_gaps': False}}, 0, 0),
])
def test_saved_completeness_is_not_inferred_from_combined_point_count(tmp_path, metadata, partial, unknown):
    row = batch()
    row['payload'].update(metadata)
    summary = run(tmp_path, [row])['summary']
    assert summary['forecast_partial_batches'] == partial
    assert summary['forecast_coverage_unknown_batches'] == unknown
