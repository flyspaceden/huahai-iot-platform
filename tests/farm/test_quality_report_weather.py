import gzip
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from huahai_iot_farm.quality_report_weather import extract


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
            return [{"source": {"station_id": "base", "version": 1,
                     "updated_at": start - timedelta(days=1),
                     "observed_point_ids": ["point"] if observed else []}}]
        assert "b.received_at<=%s AND b.issued_at<=%s" in query
        assert params == ("org", ["base"], start + timedelta(days=3), start + timedelta(days=3),
                          start + timedelta(days=1), start + timedelta(days=1), start)
        return rows
    return SimpleNamespace(org="org", all=all_rows)


def batch():
    return {"batch_id": "b1", "station_id": "base", "issued_at": "2026-10-19T12:00:00Z",
            "received_at": "2026-10-19T12:01:00Z", "payload": {"items": [
                {"valid_at": "2026-10-19T23:00:00Z", "temperature_c": "99"},
                {"valid_at": "2026-10-20T00:00:00Z", "temperature_c": "20"},
                {"valid_at": "2026-10-20T01:00:00Z", "temperature_c": "26"},
                {"valid_at": "2026-10-21T00:00:00Z", "temperature_c": "80"}]}}


def run(tmp_path, rows, name="weather.gz", observed=False):
    start = datetime(2026, 10, 20, tzinfo=UTC)
    return extract(tx(rows, observed), ["unit"], start, start + timedelta(days=1),
                   start + timedelta(days=3), archive_path=tmp_path/name)


def test_historical_only_range_and_private_complete_archive(tmp_path):
    result = run(tmp_path, [batch()])
    assert result["summary"]["forecast_points"] == 2
    assert result["summary"]["temperature_min_c"] == "20"
    assert result["summary"]["temperature_max_c"] == "26"
    assert "不代表实际" in result["summary"]["basis"]
    rows = [json.loads(line) for line in gzip.decompress((tmp_path/"weather.gz").read_bytes()).splitlines()]
    assert rows[-1]["value"] == batch()
    assert (tmp_path/"weather.gz").stat().st_mode & 0o777 == 0o600


def test_archive_name_does_not_change_content_identity(tmp_path):
    first = run(tmp_path, [batch()], "first.gz")
    second = run(tmp_path, [batch()], "second.gz")
    assert first["basis"] == second["basis"]
    assert first["archive"]["sha256"] == second["archive"]["sha256"]
    assert "file" not in first["basis"]


def test_no_forecast_does_not_invent_weather_and_observed_gap_is_explicit(tmp_path):
    result = run(tmp_path, [], observed=True)
    assert result["summary"]["state"] == "NO_SAVED_FORECAST"
    assert result["summary"]["temperature_min_c"] is None
    assert result["summary"]["observed_state"] == "NOT_AGGREGATED"
    assert result["summary"]["issues"][0]["code"] == "WEATHER_OBSERVED_NOT_AGGREGATED"


def test_existing_archive_never_overwritten(tmp_path):
    run(tmp_path, [batch()])
    before = (tmp_path/"weather.gz").read_bytes()
    with pytest.raises(FileExistsError):
        run(tmp_path, [])
    assert (tmp_path/"weather.gz").read_bytes() == before


def test_unreadable_saved_payload_is_archived_and_marked_not_invented(tmp_path):
    row = {**batch(), "payload": "资料不可解析"}
    result = run(tmp_path, [row])
    assert result["summary"]["forecast_points"] == 0
    assert result["summary"]["temperature_min_c"] is None
    assert result["summary"]["invalid_fields"] == 1
    assert result["summary"]["issues"][0]["code"] == "WEATHER_FORECAST_FIELDS_MISSING"
