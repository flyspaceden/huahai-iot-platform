import gzip
import hashlib
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from huahai_iot.metrics import METRIC_REGISTRY
from huahai_iot_farm import quality_report_weather_observed as weather
from huahai_iot_farm.repository import FarmError


def row(at, value="10", code=41101, station="base", **extra):
    return {
        "event_id": str(at) + str(value),
        "observed_at_ms": int(at.timestamp() * 1000),
        "received_at": at,
        "frozen": {
            "gateway_id": "g",
            "point_id": "p",
            "asset_id": "a",
            "channel_id": "c",
            "metric_code": code,
            "unit": METRIC_REGISTRY[code].unit if code in METRIC_REGISTRY else "μg/m³",
            "metric_name": "空气温度" if code == 41101 else "气象原值",
            "value": value,
            "source_type": "DEVICE",
            "quality": "GOOD",
            "calibration_state": "NOT_APPLICABLE",
            **extra,
        },
        "provenance": {
            "managed": True,
            "resolution_state": "RESOLVED",
            "business_station_id": station,
            "physical_asset_id": "physical",
            "effective_from": "2026-01-01T00:00:00Z",
            "deployment_period_id": "old-id",
            "deployment_version": 1,
        },
        "source_context": {
            "station_id": station,
            "source_version": 1,
            "station_source_type_at_query": "DEVICE",
        },
    }


def test_linear_statistics_are_complete_and_exact():
    start = datetime(2026, 10, 29, tzinfo=UTC)
    analysis = weather.ObservedWeatherAnalysis("base", "Asia/Shanghai", start, start + timedelta(hours=2))
    for offset, value in enumerate(["-10.1", "20.3", "30.5"]):
        analysis.add(row(start + timedelta(minutes=offset), value))
    summary = analysis.finish()
    metric = summary["channels"][0]
    assert summary["sample_count"] == 3 and metric["minimum"] == "-10.1" and metric["maximum"] == "30.5"
    assert metric["range"] == "40.6" and metric["last_value"] == "30.5"
    assert (
        metric["daily"][0]["date"] == "2026-10-29"
        and metric["daily"][0]["hours"][0]["name"] == "08时（+0800）"
    )


@pytest.mark.parametrize("code", [41115, 41116, 41117])
def test_unknown_or_non_linear_weather_keeps_raw_last_not_fake_mean_or_rain_total(code):
    start = datetime(2026, 10, 29, tzinfo=UTC)
    analysis = weather.ObservedWeatherAnalysis("base", "Asia/Shanghai", start, start + timedelta(hours=1))
    analysis.add(row(start, "359", code))
    analysis.add(row(start + timedelta(seconds=30), "1", code))
    metric = analysis.finish()["channels"][0]
    assert metric["sample_count"] == 2 and metric["last_value"] == "1"
    assert (
        metric["mean"] is None
        and metric["range"] is None
        and metric["rainfall_total"] is None
        and metric["direction_amplitude"] is None
    )
    assert metric["daily"][0]["last_value"] == "1" and metric["daily"][0]["mean"] is None


@pytest.mark.parametrize("code", [41107, 41108, 41111, 41112, 41118, 41119])
def test_known_environment_parameters_do_not_need_fake_weather_rule_tags(code):
    start = datetime(2026, 10, 29, tzinfo=UTC)
    analysis = weather.ObservedWeatherAnalysis("base", "Asia/Shanghai", start, start + timedelta(hours=1))
    analysis.add(row(start, "10", code, metric_source_family="OTHER", rule_sources=[]))
    analysis.add(
        row(start + timedelta(seconds=30), "20", code, metric_source_family="OTHER", rule_sources=[])
    )
    item = analysis.finish()["channels"][0]
    assert item["valid_count"] == 2 and item["governance_basis"] == "CANONICAL_ENVIRONMENT"
    assert item["unit"] == METRIC_REGISTRY[code].unit and item["last_value"] == "20"
    if code in (41118, 41119):
        assert item["statistic_kind"] == "RAW_LAST_ONLY" and item["mean"] is None
    else:
        assert item["statistic_kind"] == "SAMPLE_VALUES" and item["mean"] == "15"


def governed_row(at):
    value = row(
        at,
        "12",
        49171,
        metric_source_family="WEATHER_OBSERVED",
        rule_sources=["WEATHER_OBSERVED"],
        metric_version_id=str(uuid4()),
        metric_version=1,
    )
    value["source_context"]["metric_governance"] = {
        "code": 49171,
        "unit": "μg/m³",
        "value_type": "NUMBER",
        "version_id": str(uuid4()),
        "version_no": 2,
        "execution_contract": {
            "measurement_object": "空气中的合成环境物质",
            "measurement_basis": "合成口径",
            "source_family": "WEATHER_OBSERVED",
            "wire_schema": "HH-MQTT-v2",
            "decoder": "MODBUS_RTU_NUMERIC_V1",
        },
    }
    return value


def test_approved_new_environment_metric_uses_governance_and_preserves_unknown_statistics():
    start = datetime(2026, 10, 29, tzinfo=UTC)
    analysis = weather.ObservedWeatherAnalysis("base", "Asia/Shanghai", start, start + timedelta(hours=1))
    value = governed_row(start)
    # 当前批准版本可更新名称等资料，不能抹去采样时旧版与不可变计量口径。
    value["source_context"]["metric_governance"]["registry_status"] = "DEPRECATED"
    analysis.add(value)
    item = analysis.finish()["channels"][0]
    assert item["metric_code"] == 49171 and item["governance_basis"] == "APPROVED_WEATHER_FAMILY"
    assert item["last_value"] == "12" and item["mean"] is None and item["range"] is None
    assert item["statistic_kind"] == "RAW_LAST_ONLY" and "尚未指定" in item["statistic_note"]


@pytest.mark.parametrize(
    "bad",
    [
        "missing",
        "other",
        "water",
        "wire",
        "decoder",
        "empty_basis",
        "unit",
        "version",
        "ingest_version",
        "soil",
    ],
)
def test_new_metrics_cannot_gain_shared_environment_access_from_arbitrary_frozen_tag(bad):
    start = datetime(2026, 10, 29, tzinfo=UTC)
    analysis = weather.ObservedWeatherAnalysis("base", "Asia/Shanghai", start, start + timedelta(hours=1))
    value = governed_row(start)
    proof = value["source_context"]["metric_governance"]
    if bad == "missing":
        value["source_context"].pop("metric_governance")
    elif bad in {"other", "water"}:
        proof["execution_contract"]["source_family"] = bad.upper()
    elif bad == "wire":
        proof["execution_contract"]["wire_schema"] = "unapproved"
    elif bad == "decoder":
        proof["execution_contract"]["decoder"] = "unapproved"
    elif bad == "empty_basis":
        proof["execution_contract"]["measurement_basis"] = ""
    elif bad == "unit":
        proof["unit"] = "mg/L"
    elif bad == "version":
        proof["version_no"] = 0
    elif bad == "ingest_version":
        value["frozen"].pop("metric_version_id")
    elif bad == "soil":
        value["frozen"].update(metric_code=41301, unit=METRIC_REGISTRY[41301].unit)
        proof.update(code=41301, unit=METRIC_REGISTRY[41301].unit)
    before = deepcopy(value)
    with pytest.raises(FarmError, match="口径|依据"):
        analysis.add(value)
    assert value == before


def test_original_test_flags_excluded_query_time_inactive_state_does_not_erase_history():
    start = datetime(2026, 10, 29, tzinfo=UTC)
    analysis = weather.ObservedWeatherAnalysis("base", "Asia/Shanghai", start, start + timedelta(hours=1))
    valid = row(start)
    valid["source_context"].update(
        station_status_at_query="INACTIVE", station_source_type_at_query="TEST_GENERATOR"
    )
    analysis.add(valid)
    analysis.add(row(start + timedelta(seconds=30), source_type="TEST_GENERATOR"))
    analysis.add(row(start + timedelta(seconds=60), station_data_truth_at_ingest="TEST_ONLY"))
    summary = analysis.finish()
    metric = summary["channels"][0]
    assert summary["sample_count"] == 3 and summary["valid_samples"] == 1 and summary["excluded_samples"] == 2
    assert metric["daily"][0]["sample_count"] == 3 and metric["daily"][0]["excluded_count"] == 2


def test_real_v2_weather_decoder_freeze_is_preserved_and_not_promoted_to_valid():
    from huahai_iot.mqtt_v2 import crc16, parse_v2, resolve_sample
    from huahai_iot.sensor_configuration import GatewayConfiguration

    start = datetime(2026, 10, 29, tzinfo=UTC)
    config = GatewayConfiguration.model_validate(
        {
            "node_id": "weather",
            "buses": [{"bus_id": "bus"}],
            "devices": [
                {
                    "asset_id": "a",
                    "point_id": "p",
                    "bus_id": "bus",
                    "modbus_address": 1,
                    "interval_seconds": 30,
                    "template": {
                        "template_id": "weather-contract",
                        "version": 1,
                        "source_ref": "synthetic:weather",
                        "blocks": [{"block_id": "temperature", "function": 3, "start": 505, "count": 1}],
                        "outputs": [
                            {
                                "channel_key": "air",
                                "metric_code": 41101,
                                "unit": "℃",
                                "block_id": "temperature",
                                "register_offset": 0,
                                "data_type": "s16",
                                "byte_order": "AB",
                                "scale": 0.1,
                            }
                        ],
                    },
                    "channels": [{"channel_id": "c", "channel_key": "air", "binding_revision": 1}],
                }
            ],
        }
    )
    frame = bytes([1, 3, 2, 0xFF, 0x9B])
    packet = parse_v2(
        "huahai/v1/devices/weather/telemetry",
        json.dumps(
            {
                "schema": "HH-MQTT-v2",
                "message_id": "weather-contract",
                "payload": {
                    "node_id": "weather",
                    "channel_id": "c",
                    "config_epoch": 1,
                    "config_revision": 1,
                    "binding_revision": 1,
                    "metric_code": 41101,
                    "observed_at_ms": int(start.timestamp() * 1000),
                    "value": -10.1,
                    "raw_frame_hex": (frame + crc16(frame)).hex(),
                },
            }
        ).encode(),
    )
    frozen = resolve_sample(packet, config, now_ms=int(start.timestamp() * 1000))
    assert frozen["quality"] == "SUSPECT" and frozen["calibration_state"] == "UNVERIFIED"
    assert frozen["metric_code"] == 41101 and frozen["value"] == -10.1
    value = row(start)
    value["frozen"] = {**frozen, "source_type": "DEVICE", "gateway_id": "g"}
    before = dict(value["frozen"])
    analysis = weather.ObservedWeatherAnalysis("base", "Asia/Shanghai", start, start + timedelta(hours=1))
    analysis.add(value)
    summary = analysis.finish()
    assert summary["sample_count"] == 1 and summary["valid_samples"] == 0
    assert summary["channels"][0]["excluded_reasons"] == {"采集质量待核": 1}
    assert value["frozen"] == before


def test_missing_timezone_preserves_whole_period_values_without_fabricating_local_days():
    start = datetime(2026, 10, 29, tzinfo=UTC)
    analysis = weather.ObservedWeatherAnalysis("base", None, start, start + timedelta(hours=1))
    analysis.add(row(start))
    summary = analysis.finish()
    assert summary["daily_state"] == "TIME_ZONE_UNKNOWN"
    assert summary["channels"][0]["daily"] == [] and summary["channels"][0]["mean"] == "10"


def test_dst_repeated_hour_and_probe_versions_stay_separate():
    start = datetime(2026, 11, 1, 5, tzinfo=UTC)
    analysis = weather.ObservedWeatherAnalysis("base", "America/New_York", start, start + timedelta(hours=3))
    analysis.add(row(start + timedelta(minutes=30)))
    analysis.add(row(start + timedelta(hours=1, minutes=30)))
    hours = analysis.finish()["channels"][0]["daily"][0]["hours"]
    assert {item["name"] for item in hours} == {"01时（-0400）", "01时（-0500）"}
    moved = row(start + timedelta(hours=2))
    moved["provenance"]["effective_from"] = "2026-11-01T07:00:00Z"
    analysis.add(moved)
    assert len(analysis.finish()["channels"]) == 2


def test_sydney_repeated_hour_is_ordered_by_actual_time_not_offset_text():
    start = datetime(2026, 4, 4, 15, tzinfo=UTC)
    analysis = weather.ObservedWeatherAnalysis("base", "Australia/Sydney", start, start + timedelta(hours=2))
    analysis.add(row(start + timedelta(minutes=30), "11"))
    analysis.add(row(start + timedelta(hours=1, minutes=30), "10"))
    hours = analysis.finish()["channels"][0]["daily"][0]["hours"]
    assert [item["name"] for item in hours] == ["02时（+1100）", "02时（+1000）"]
    assert [item["last_value"] for item in hours] == ["11", "10"]


@pytest.mark.parametrize("bad", ["station", "metric", "range", "source"])
def test_contract_failures_never_become_no_weather_data(bad):
    start = datetime(2026, 10, 29, tzinfo=UTC)
    analysis = weather.ObservedWeatherAnalysis("base", "Asia/Shanghai", start, start + timedelta(hours=1))
    value = row(start)
    if bad == "station":
        value["source_context"]["station_id"] = "other"
    if bad == "metric":
        value["frozen"]["metric_code"] = 41206
    if bad == "range":
        value["observed_at_ms"] = int((start + timedelta(hours=2)).timestamp() * 1000)
    if bad == "source":
        value["provenance"]["resolution_state"] = "UNPROVEN"
    with pytest.raises(FarmError):
        analysis.add(value)


class Tx:
    org = "org"

    def __init__(self, report, rows):
        self.report = report
        self.rows = rows
        self.rpc = 0
        self.queries = []

    def all(self, sql, params=()):
        self.queries.append((sql, params))
        if "array_agg(DISTINCT u.unit_id" in sql:
            return [
                {
                    "station_id": "base",
                    "name": "基地",
                    "business_timezone": "Asia/Shanghai",
                    "timezone_version": 1,
                    "target_unit_ids": ["a", "b"],
                }
            ]
        if "WITH periods" in sql:
            return [
                {
                    "snapshot": {
                        "station_id": "base",
                        "version": 1,
                        "observed_point_ids": ["p"],
                        "updated_at": self.report["time_from"],
                    },
                    "valid_from": self.report["time_from"],
                    "valid_until": self.report["time_to"],
                }
            ]
        if "quality_report_weather_rows" in sql:
            self.rpc += 1
            return self.rows
        raise AssertionError(sql)


def test_streams_more_than_2000_same_timestamp_and_base_not_repeated_for_two_ponds(tmp_path):
    start = datetime(2026, 10, 29, tzinfo=UTC)
    report = {"unit_ids": ["a", "b"], "time_from": start, "time_to": start + timedelta(hours=1)}
    values = [{**row(start + timedelta(minutes=1), "1"), "event_id": str(index)} for index in range(3001)]
    tx = Tx(report, values)
    path = tmp_path / "weather.gz"
    summary = weather.extract(
        tx,
        report,
        {"job_id": "job", "lease_token": "token", "data_cutoff_at": start + timedelta(days=1)},
        archive_path=path,
    )
    assert (
        summary["summary"]["sample_count"] == 3001
        and summary["summary"]["valid_samples"] == 3001
        and tx.rpc == 1
    )
    assert len(summary["summary"]["stations"]) == 1
    with gzip.open(path, "rt") as source:
        assert sum(json.loads(line)["kind"] == "WEATHER_OBSERVATION" for line in source) == 3001
    assert summary["archive"]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert path.stat().st_mode & 0o777 == 0o600


def test_time_chunks_over_31_days_same_cutoff_and_no_existing_archive_overwrite(tmp_path):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    report = {"unit_ids": ["a", "b"], "time_from": start, "time_to": start + timedelta(days=70)}
    tx = Tx(report, [])
    path = tmp_path / "weather.gz"
    job = {"job_id": "job", "lease_token": "token", "data_cutoff_at": start + timedelta(days=71)}
    summary = weather.extract(tx, report, job, archive_path=path)
    assert tx.rpc == 3 and summary["summary"]["sample_count"] == 0
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        weather.extract(tx, report, job, archive_path=path)
    assert path.read_bytes() == before


def test_configuration_coverage_is_not_claimed_as_sampling_coverage(tmp_path):
    start = datetime(2026, 10, 29, tzinfo=UTC)
    report = {"unit_ids": ["a", "b"], "time_from": start, "time_to": start + timedelta(days=2)}

    class PartialTx(Tx):
        def all(self, sql, params=()):
            values = super().all(sql, params)
            if "WITH periods" in sql:
                values[0]["valid_from"] = start + timedelta(days=1)
            return values

    result = weather.extract(
        PartialTx(report, []),
        report,
        {"job_id": "job", "lease_token": "token", "data_cutoff_at": start + timedelta(days=3)},
        archive_path=tmp_path / "partial.gz",
    )
    station = result["summary"]["stations"][0]
    assert station["source_coverage_state"] == "PARTIAL"
    assert station["configured_windows"][0]["time_from"] == "2026-10-30T00:00:00+00:00"
    assert station["state"] == "NO_PROVABLE_OBSERVATIONS"
    assert "不代表采样无缺测" in station["source_coverage_note"]


def test_report_frozen_timezone_survives_later_site_timezone_change(tmp_path):
    start = datetime(2026, 10, 28, 17, tzinfo=UTC)
    report = {
        "unit_ids": ["a", "b"],
        "time_from": start,
        "time_to": start + timedelta(hours=1),
        "time_zone": "Asia/Shanghai",
    }

    class ChangedSiteTx(Tx):
        def __init__(self, *args, site_zone):
            super().__init__(*args)
            self.site_zone = site_zone

        def all(self, sql, params=()):
            values = super().all(sql, params)
            if "array_agg(DISTINCT u.unit_id" in sql:
                values[0].update(business_timezone=self.site_zone, timezone_version=987)
            return values

    results = []
    for index, site_zone in enumerate(["America/New_York", "Etc/UTC"]):
        results.append(
            weather.extract(
                ChangedSiteTx(report, [row(start)], site_zone=site_zone),
                report,
                {"job_id": "job", "lease_token": "token", "data_cutoff_at": start + timedelta(days=1)},
                archive_path=tmp_path / (str(index) + ".gz"),
            )
        )
    station = results[0]["summary"]["stations"][0]
    assert station["channels"][0]["daily"][0]["date"] == "2026-10-29"
    assert station["business_timezone"] == "Asia/Shanghai"
    assert station["time_zone_basis"] == "REPORT_SNAPSHOT"
    assert station["timezone_version"] is None
    assert results[0]["basis"]["content_sha256"] == results[1]["basis"]["content_sha256"]
    assert results[0]["archive"]["sha256"] != results[1]["archive"]["sha256"]


@pytest.mark.parametrize("zone", [None, "Invalid/Zone"])
def test_missing_report_timezone_does_not_borrow_current_site_timezone(tmp_path, zone):
    start = datetime(2026, 10, 28, 17, tzinfo=UTC)
    report = {
        "unit_ids": ["a", "b"],
        "time_from": start,
        "time_to": start + timedelta(hours=1),
        "time_zone": zone,
    }
    result = weather.extract(
        Tx(report, [row(start)]),
        report,
        {"job_id": "job", "lease_token": "token", "data_cutoff_at": start + timedelta(days=1)},
        archive_path=tmp_path / "unknown.gz",
    )
    station = result["summary"]["stations"][0]
    assert station["daily_state"] == "TIME_ZONE_UNKNOWN" and station["business_timezone"] is None
    assert station["time_zone_basis"] == "UNKNOWN_REPORT_TIME_ZONE"
    assert station["channels"][0]["daily"] == [] and station["channels"][0]["mean"] == "10"


def test_multiple_bases_without_per_base_frozen_zones_do_not_borrow_report_first_base_zone(tmp_path):
    start = datetime(2026, 10, 28, 17, tzinfo=UTC)
    report = {
        "unit_ids": ["a", "b"],
        "time_from": start,
        "time_to": start + timedelta(hours=1),
        "time_zone": "Asia/Shanghai",
    }

    class MultipleTx(Tx):
        def all(self, sql, params=()):
            values = super().all(sql, params)
            if "array_agg(DISTINCT u.unit_id" in sql:
                return [
                    {**values[0], "target_unit_ids": ["a"]},
                    {
                        **values[0],
                        "station_id": "base2",
                        "target_unit_ids": ["b"],
                        "business_timezone": "America/New_York",
                    },
                ]
            if "quality_report_weather_rows" in sql:
                return [row(start, station=params[2])]
            return values

    result = weather.extract(
        MultipleTx(report, []),
        report,
        {"job_id": "job", "lease_token": "token", "data_cutoff_at": start + timedelta(days=1)},
        archive_path=tmp_path / "multiple.gz",
    )
    assert result["summary"]["valid_samples"] == 2
    for station in result["summary"]["stations"]:
        assert station["business_timezone"] is None and station["timezone_version"] is None
        assert station["daily_state"] == "TIME_ZONE_UNKNOWN" and station["channels"][0]["daily"] == []
        assert station["time_zone_basis"] == "UNKNOWN_MULTIBASE_TIME_ZONES"


def test_raw_period_id_rebuild_does_not_change_semantic_content_hash(tmp_path):
    start = datetime(2026, 10, 29, tzinfo=UTC)
    report = {"unit_ids": ["a", "b"], "time_from": start, "time_to": start + timedelta(hours=1)}
    first = row(start)
    second = row(start)
    second["provenance"].update(deployment_period_id="new-id", deployment_version=2)
    hashes = []
    archives = []
    for index, value in enumerate([first, second]):
        result = weather.extract(
            Tx(report, [value]),
            report,
            {"job_id": "job", "lease_token": "token", "data_cutoff_at": start + timedelta(days=1)},
            archive_path=tmp_path / str(index),
        )
        hashes.append(result["basis"]["content_sha256"])
        archives.append(result["archive"]["sha256"])
    assert hashes[0] == hashes[1] and archives[0] != archives[1]


def test_109_is_only_scoped_read_rpc_without_legacy_truncation_or_current_active_filters():
    sql = (
        Path(__file__).parents[2] / "sql/postgresql/farm/109_quality_report_weather_observed.sql"
    ).read_text()
    assert "CREATE TABLE" not in sql and "CREATE OR REPLACE" not in sql
    assert "LIMIT" not in sql and "page_size" not in sql
    assert "j.lease_token=selected_token" in sql and "j.target_generation=r.expected_generation" in sql
    assert "e.received_at<=cutoff AND e.stored_at<=cutoff" in sql
    assert "u.unit_id=ANY(r.unit_ids)" in sql and "u.station_id=selected_station" in sql
    historical = sql[:sql.index("CREATE FUNCTION farm.environment_source_point_options")]
    assert "g.auth_status='ACTIVE'" not in historical and "status='ACTIVE'" not in historical
    assert "attribution->>'business_station_id'=selected_station::text" in sql
    assert "weather_points" not in sql and "observed_point_ids" in sql
    assert "'41107','41108'" in sql and "'41118','41119'" in sql
    assert "JOIN approved_metrics metric" in sql and "iot.runtime_metric_catalog()" in sql
    assert "iot.runtime_metric_source_codes('WEATHER_OBSERVED')" in sql
    assert "iot.runtime_metric_source_codes('WATER')" in sql
    assert "AND NOT e.frozen->>'metric_code'=ANY" in sql
    assert "iot.metric_execution_contract_valid" in sql
    assert "farm.screen_pond_actual_history_started" in sql
    assert "e.logical_then->>'resolution_state'='RESOLVED'" in sql
    assert "i.original_identity=farm.screen_pond_channel_identity(e.event_id)" in sql
    assert "i.original_identity_hash=encode(public.digest" in sql
    assert "m.recorded_at<=cutoff" in sql and "e.observed_at_ms<=extract(epoch FROM m.cutoff_at)*1000" in sql
    selector = sql[sql.index("CREATE FUNCTION farm.environment_source_point_options") :]
    assert "iot.channel_public_latest" in selector and "interval '7 days'" in selector
    assert "g.auth_status='ACTIVE'" in selector and "cs.reported_revision=v.revision" in selector
    assert "e.attribution->>'is_current'='true'" in selector
    assert "org.status='ACTIVE'" in selector and "farm.can_read_unit" in selector
    assert "'metric_codes',p.metric_codes" in selector and "'value'," not in selector
