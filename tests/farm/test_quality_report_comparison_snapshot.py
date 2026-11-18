from copy import deepcopy
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from huahai_iot_farm.quality_report_analysis import SamplingAnalysis
from huahai_iot_farm.quality_report_weather_observed import ObservedWeatherAnalysis

START = datetime(2026, 10, 29, tzinfo=UTC)
UNIT = "11111111-1111-4111-8111-111111111111"
STATION = "22222222-2222-4222-8222-222222222222"
PHYSICAL = "33333333-3333-4333-8333-333333333333"
VERSION = "44444444-4444-4444-8444-444444444444"


def water(at=START, **extra):
    return {
        "unit_id": UNIT,
        "observed_at": at,
        "frozen": {
            "point_id": "p",
            "gateway_id": "g",
            "asset_id": "a",
            "channel_id": "c",
            "metric_code": 41206,
            "unit": "mg/L",
            "metric_unit": "mg/L",
            "metric_version_id": VERSION,
            "metric_version": 1,
            "metric_semantic_hash": "a" * 64,
            "source_type": "DEVICE",
            "quality": "GOOD",
            "calibration_state": "VALID",
            "value": "5",
            "interval_seconds": 60,
            **extra,
        },
        "position": {"state": "RESOLVED", "version": 1, "position_epoch": "actual-position"},
        "provenance": {
            "managed": True,
            "resolution_state": "RESOLVED",
            "unit_id": UNIT,
            "physical_asset_id": PHYSICAL,
            "effective_from": "2026-01-01T00:00:00Z",
            "deployment_period_id": "derived-a",
        },
    }


def environment(at=START, **extra):
    result = water(at)
    result["observed_at_ms"] = int(at.timestamp() * 1000)
    result["frozen"].update(
        metric_code=41101, unit="℃", metric_unit="℃", calibration_state="NOT_APPLICABLE", **extra
    )
    result["provenance"]["business_station_id"] = STATION
    result["source_context"] = {"station_id": STATION, "source_version": 1}
    return result


def test_comparison_water_keeps_segments_while_identity_ignores_derived_period_ids():
    analysis = SamplingAnalysis("Asia/Shanghai", START, START + timedelta(days=1), comparison=True)
    first = water()
    same = water(START + timedelta(minutes=1), value="7")
    same["provenance"]["deployment_period_id"] = "regenerated-id"
    same["position"]["version"] = 9
    changed = water(START + timedelta(minutes=2), metric_semantic_hash="b" * 64)
    for row in (first, same, changed):
        analysis.add(row)
    channels = analysis.finish()["channels"]
    assert len(channels) == 3
    assert channels[0]["sample_count"] == channels[1]["sample_count"] == 1
    assert channels[0]["comparison_identity"] == channels[1]["comparison_identity"]
    assert channels[0]["position_version"] == 1 and channels[1]["position_version"] == 9
    assert channels[0]["comparison_identity"]["scope_id"] == UNIT
    assert channels[2]["comparison_identity"]["metric_semantic_hash"] == "b" * 64


def test_comparison_environment_uses_station_and_splits_semantic_versions():
    analysis = ObservedWeatherAnalysis(
        STATION, "Asia/Shanghai", START, START + timedelta(days=1), comparison=True
    )
    first = environment()
    second = environment(START + timedelta(minutes=1), metric_semantic_hash="b" * 64)
    analysis.add(first)
    analysis.add(second)
    channels = analysis.finish()["channels"]
    assert len(channels) == 2
    assert channels[0]["comparison_identity"]["scope_id"] == STATION
    assert channels[0]["comparison_identity"]["source_id"] == PHYSICAL


def analyze(row, *, comparison=True):
    result = SamplingAnalysis("Asia/Shanghai", START, START + timedelta(days=1), comparison=comparison)
    result.add(row)
    return result.finish()


@pytest.mark.parametrize(
    "change",
    [
        ("frozen", "metric_semantic_hash", None),
        ("frozen", "metric_version_id", None),
        ("frozen", "metric_version", 0),
        ("frozen", "metric_unit", "µg/L"),
        ("provenance", "physical_asset_id", None),
        ("provenance", "resolution_state", "CONFLICT"),
        ("provenance", "unit_id", STATION),
        ("position", "position_epoch", None),
        ("position", "state", "CONFLICT"),
        ("position", "state", "UNPROVEN"),
    ],
)
def test_missing_or_conflicting_proofs_never_become_equal_identity(change):
    value = water()
    group, key, field = change
    value[group][key] = field
    metric = analyze(value)["channels"][0]
    assert metric["comparison_identity"] is None
    assert metric["sample_count"] == 1


def test_confirmed_legacy_needs_binding_and_real_position_not_manifest_id():
    value = water()
    value["provenance"] = {
        "managed": False,
        "resolution_state": "RESOLVED",
        "unit_id": UNIT,
        "basis": "LEGACY_CONFIRMED",
        "manifest_id": VERSION,
    }
    assert analyze(value)["channels"][0]["comparison_identity"] is None
    value["provenance"].update(binding_id=VERSION, valid_from="2026-01-01T00:00:00Z")
    identity = analyze(value)["channels"][0]["comparison_identity"]
    assert identity["source_kind"] == "LEGACY_CONFIRMED" and identity["source_id"] == VERSION


def test_relocation_and_unresolved_move_never_pair_with_previous_position():
    analysis = SamplingAnalysis("Asia/Shanghai", START, START + timedelta(days=1), comparison=True)
    first = water()
    second = water(START + timedelta(minutes=1))
    second["position"]["position_epoch"] = "actual-new-position"
    unresolved = water(START + timedelta(minutes=2))
    unresolved["position"].update(state="NOT_CONFIGURED", has_moved=True)
    for row in (first, second, unresolved):
        analysis.add(row)
    rows = analysis.finish()["channels"]
    assert len(rows) == 3
    assert rows[0]["comparison_identity"] != rows[1]["comparison_identity"]
    assert rows[2]["comparison_identity"] is None


def test_environment_derived_configuration_and_period_ids_do_not_define_identity():
    analysis = ObservedWeatherAnalysis(
        STATION, "Asia/Shanghai", START, START + timedelta(days=1), comparison=True
    )
    first = environment()
    second = environment(START + timedelta(minutes=1), value="7", config_revision=2)
    second["provenance"].update(deployment_period_id="derived-b", installation_period_id="derived-c")
    second["source_context"]["source_version"] = 2
    analysis.add(first)
    analysis.add(second)
    rows = analysis.finish()["channels"]
    assert len(rows) == 2 and all(row["sample_count"] == 1 for row in rows)
    assert rows[0]["comparison_identity"] == rows[1]["comparison_identity"]
    moved = environment(START + timedelta(minutes=2))
    moved["provenance"]["effective_from"] = "2026-10-29T00:01:30Z"
    analysis.add(moved)
    assert len(analysis.finish()["channels"]) == 3


def test_environment_never_uses_current_governance_to_fill_missing_frozen_semantics():
    value = environment()
    value["frozen"].pop("metric_semantic_hash")
    value["source_context"]["metric_governance"] = {
        "version_id": VERSION,
        "version_no": 1,
        "metric_semantic_hash": "a" * 64,
    }
    analysis = ObservedWeatherAnalysis(
        STATION, "Asia/Shanghai", START, START + timedelta(days=1), comparison=True
    )
    analysis.add(value)
    assert analysis.finish()["channels"][0]["comparison_identity"] is None


def window(start=START):
    return {
        "unit_id": UNIT,
        "time_from": start,
        "time_to": start + timedelta(days=1),
        "time_zone": "Asia/Shanghai",
        "date_from": start.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat(),
        "date_to": (start + timedelta(days=1, microseconds=-1))
        .astimezone(ZoneInfo("Asia/Shanghai"))
        .date()
        .isoformat(),
    }


def report():
    return {
        "report_id": VERSION,
        "report_type": "POND_PERIOD",
        "unit_ids": [UNIT],
        "batch_id": None,
        **window(),
        "comparison_spec": {
            "version": 1,
            **{k: v for k, v in window(START - timedelta(days=3)).items() if k != "unit_id"},
            "selector": {"mode": "CUSTOM", "date_from": "2026-10-26", "date_to": "2026-10-27"},
        },
    }


def minimal_snapshot(at=START, value="5"):
    from huahai_iot_farm.repository import digest

    row = water(at, value=value)
    stats = SamplingAnalysis("Asia/Shanghai", at, at + timedelta(days=1), comparison=True)
    stats.add(row)
    basis = {"records": [], "range": window(at), "private": "not-public"}
    return {
        "summary": {
            "test_only": False,
            "monitoring": stats.finish(),
            "weather": {"observed": {"stations": []}},
            "production": {
                "records": 1,
                "feeding_kg": "1",
                "estimated_records": 0,
                "unreviewed_records": 0,
                **{
                    k: "0"
                    for k in (
                        "stock_count",
                        "mortality_count",
                        "harvest_count",
                        "transfer_in_count",
                        "transfer_out_count",
                    )
                },
            },
            "alerts": {"count": 0, "forecast_count": 0, "items": []},
            "limitations": [
                {"code": "COMPARISON_NOT_IMPLEMENTED", "message": "old"},
                {"code": "KEEP", "message": "保留"},
            ],
        },
        "evidence": [{"id": "record:revision", "kind": "PRODUCTION", "source_id": "record-id"}],
        "basis": basis,
        "content_sha256": digest(basis),
        "data_cutoff_at": START + timedelta(days=2),
        "observation_file": "private-data.jsonl.gz",
        "observation_sha256": "e" * 64,
        "weather_archive": {"file": "private-forecast.gz", "sha256": "f" * 64},
        "weather_observed_archive": {"file": "private-environment.gz", "sha256": "0" * 64},
    }


def test_no_comparison_returns_exact_same_object_and_hash_without_any_dependencies():
    from huahai_iot_farm.quality_report_comparison_snapshot import attach_comparison

    value = minimal_snapshot()
    before = deepcopy(value)

    class Trap:
        def __getattribute__(self, name):
            raise AssertionError("普通报告不应读取比较依赖")

    result = attach_comparison(Trap(), {}, Trap(), value, Trap(), lambda: pytest.fail("heartbeat"))
    assert result is value and result == before


def test_reference_is_full_independent_window_same_job_cutoff_and_private_snapshot(monkeypatch):
    from huahai_iot_farm import quality_report_facts as facts
    from huahai_iot_farm.quality_report_comparison_snapshot import attach_comparison
    from huahai_iot_farm.repository import digest

    a = minimal_snapshot()
    b = minimal_snapshot(START - timedelta(days=3), "3")
    before_a, before_b = deepcopy(a), deepcopy(b)
    record = report()
    original_report = deepcopy(record)
    job = {"job_id": VERSION, "lease_token": PHYSICAL, "data_cutoff_at": a["data_cutoff_at"]}
    calls, ticks = [], []

    def extract(tx, selected, actual_job, storage, **options):
        calls.append((tx, selected, actual_job, storage, options))
        return b

    monkeypatch.setattr(facts, "extract", extract)
    result = attach_comparison("tx", record, job, a, "private-storage", lambda: ticks.append(True))
    assert len(calls) == 1 and calls[0][0] == "tx" and calls[0][2] is job
    assert calls[0][1]["unit_ids"] == [UNIT]
    assert calls[0][1]["time_from"] == START - timedelta(days=3)
    assert calls[0][1]["time_to"] == START - timedelta(days=2)
    assert calls[0][1]["time_zone"] == "Asia/Shanghai"
    assert calls[0][4]["selected_window"] == "REFERENCE" and len(ticks) == 2
    assert result["summary"]["comparison"]["water"][0]["differences"]["mean"] == "2"
    assert "private-data" not in repr(result["summary"]["comparison"])
    assert result["comparison_reference"] is b
    assert result["evidence"][-1] == {
        "id": "reference:record:revision",
        "kind": "PRODUCTION",
        "source_id": "record-id",
    }
    assert result["basis"]["comparison"]["reference_content_sha256"] == b["content_sha256"]
    assert result["content_sha256"] == digest(result["basis"]) != a["content_sha256"]
    assert result["summary"]["limitations"] == [{"code": "KEEP", "message": "保留"}]
    assert (a, b, record) == (before_a, before_b, original_report)
    counts = result["summary"]["comparison"]["production"]
    assert next(x for x in counts if x["field"] == "stock_count")["state"] == "UNKNOWN_UNIT"


@pytest.mark.parametrize("change", ["batch", "unit", "zone", "future", "unknown_cutoff"])
def test_invalid_comparison_never_reads_reference(monkeypatch, change):
    from huahai_iot_farm import quality_report_facts as facts
    from huahai_iot_farm.quality_report_comparison_snapshot import attach_comparison
    from huahai_iot_farm.repository import FarmError

    record, current = report(), minimal_snapshot()
    job = {"data_cutoff_at": current["data_cutoff_at"]}
    if change == "batch":
        record["report_type"] = "BATCH"
    if change == "unit":
        record["unit_ids"] = [STATION]
    if change == "zone":
        record["comparison_spec"]["time_zone"] = "UTC"
    if change == "future":
        record["comparison_spec"]["time_to"] = START + timedelta(days=3)
    if change == "unknown_cutoff":
        current["data_cutoff_at"] = None
    monkeypatch.setattr(facts, "extract", lambda *a, **k: pytest.fail("无效范围不能取数"))
    with pytest.raises(FarmError):
        attach_comparison(object(), record, job, current, "unused")


def test_reference_change_or_selector_change_creates_new_basis_hash(monkeypatch):
    from huahai_iot_farm import quality_report_facts as facts
    from huahai_iot_farm.quality_report_comparison_snapshot import attach_comparison

    a, b = minimal_snapshot(), minimal_snapshot(START - timedelta(days=3))
    monkeypatch.setattr(facts, "extract", lambda *args, **kwargs: b)
    r = report()
    job = {"data_cutoff_at": a["data_cutoff_at"]}
    first = attach_comparison(None, r, job, a, "unused")
    b["content_sha256"] = "c" * 64
    second = attach_comparison(None, r, job, a, "unused")
    r["comparison_spec"]["selector"] = {"mode": "PREVIOUS_EQUAL_DAYS"}
    third = attach_comparison(None, r, job, a, "unused")
    assert len({x["content_sha256"] for x in (first, second, third)}) == 3


def test_plain_analysis_outputs_retain_pre_change_hashes_and_no_comparison_fields():
    from huahai_iot_farm.repository import digest

    water_result = analyze(water(), comparison=False)
    analysis = ObservedWeatherAnalysis(STATION, "Asia/Shanghai", START, START + timedelta(days=1))
    analysis.add(environment())
    weather_result = analysis.finish()
    assert water_result["automatically_checked_samples"] == 0
    assert weather_result["automatically_checked_samples"] == 0
    assert "未据此认定人工校准合格" in water_result["automatic_check_basis"]
    assert digest(water_result) == "bf607f7f1d06554a78fc15bb75b9c75a2c8c9c720543d5ea4bccebc93401877f"
    assert digest(weather_result) == "c0ab5869a08330bd3a236de66a20419c21d507e6fb990412617520c8864b32c3"
    assert all(
        "comparison_identity" not in row
        for summary in (water_result, weather_result)
        for row in summary["channels"]
    )


def test_real_fact_extractor_reads_each_whole_window_with_its_own_context_and_archives(tmp_path):
    import gzip
    import json

    from test_quality_report_fact_boundaries import FactsTx

    from huahai_iot_farm import quality_report_facts as facts
    from huahai_iot_farm.quality_report_comparison_snapshot import attach_comparison
    from huahai_iot_farm.quality_report_facts import epoch_ms_ceil

    record = report()
    job = {"job_id": VERSION, "lease_token": PHYSICAL, "data_cutoff_at": START + timedelta(days=2)}

    class Tx(FactsTx):
        def __init__(self):
            super().__init__(record)
            self.context_calls = []
            self.sampling_calls = []

        def one(self, sql, params=()):
            self.context_calls.append((sql, params))
            if "quality_report_window_context" in sql:
                assert params == (job["job_id"], job["lease_token"], "REFERENCE")
                raw = super().one("quality_report_point_context", params)["value"]
                return {"value": {**raw, "selected_window": "REFERENCE"}}
            assert params == (job["job_id"], job["lease_token"])
            return super().one(sql, params)

        def all(self, sql, params=()):
            if "quality_report_channel_rows" in sql:
                self.sampling_calls.append(params)
                at = datetime.fromtimestamp(params[-2] / 1000, UTC)
                value = water(at, value="5" if at == START else "3")
                value.update(event_id="reading-" + at.isoformat(), observed_at_ms=params[-2], received_at=at)
                return [value]
            return super().all(sql, params)

    tx = Tx()
    current = facts.extract(tx, record, job, tmp_path)
    result = attach_comparison(tx, record, job, current, tmp_path)
    assert len(tx.context_calls) == 2
    assert "quality_report_point_context" in tx.context_calls[0][0]
    assert "quality_report_window_context" in tx.context_calls[1][0]
    assert [(p[-2], p[-1]) for p in tx.sampling_calls] == [
        (epoch_ms_ceil(START), epoch_ms_ceil(START + timedelta(days=1))),
        (epoch_ms_ceil(START - timedelta(days=3)), epoch_ms_ceil(START - timedelta(days=2))),
    ]
    reference = result["comparison_reference"]
    assert reference["basis"]["context"]["source_context"]["selected_window"] == "REFERENCE"
    assert reference["data_cutoff_at"] == current["data_cutoff_at"] == job["data_cutoff_at"]
    assert reference["observation_file"] != current["observation_file"]
    for snapshot, at in ((current, START), (reference, START - timedelta(days=3))):
        with gzip.open(tmp_path / snapshot["observation_file"], "rt") as stream:
            lines = [json.loads(line) for line in stream]
        assert len(lines) == 1 and lines[0]["observed_at_ms"] == epoch_ms_ceil(at)
        assert (tmp_path / snapshot["observation_file"]).stat().st_mode & 0o777 == 0o600
    assert result["summary"]["comparison"]["water"][0]["differences"]["mean"] == "2"
    assert all(row["id"].startswith("reference:") for row in result["evidence"][len(current["evidence"]) :])
    assert len(list(tmp_path.iterdir())) == 6


def test_reference_read_failure_is_not_empty_success_or_mutation(monkeypatch):
    from huahai_iot_farm import quality_report_facts as facts
    from huahai_iot_farm.quality_report_comparison_snapshot import attach_comparison

    a = minimal_snapshot()
    before = deepcopy(a)

    def extract(*args, **kwargs):
        raise RuntimeError("lease changed")

    monkeypatch.setattr(facts, "extract", extract)
    with pytest.raises(RuntimeError, match="lease changed"):
        attach_comparison(None, report(), {"data_cutoff_at": a["data_cutoff_at"]}, a, "unused")
    assert a == before


def test_multiple_source_versions_remain_separate_instead_of_first_frame_metadata():
    analysis = ObservedWeatherAnalysis(
        STATION, "Asia/Shanghai", START, START + timedelta(days=1), comparison=True
    )
    first = environment(config_revision=1, binding_revision=1)
    second = environment(START + timedelta(minutes=1), config_revision=2, binding_revision=2)
    second["source_context"]["source_version"] = 2
    for value in (first, second):
        analysis.add(value)
    channels = analysis.finish()["channels"]
    assert len(channels) == 2
    assert [(r["config_revision"], r["binding_revision"], r["source_version"]) for r in channels] == [
        (1, 1, 1),
        (2, 2, 2),
    ]


def test_plain_complete_fact_content_hash_matches_old_source(tmp_path):
    from test_quality_report_fact_boundaries import FactsTx

    from huahai_iot_farm import quality_report_facts as facts
    from huahai_iot_farm.repository import digest

    record = report()
    record.pop("comparison_spec")
    job = {"job_id": VERSION, "lease_token": PHYSICAL, "data_cutoff_at": START + timedelta(days=2)}
    result = facts.extract(FactsTx(record), record, job, tmp_path)
    assert result["basis"]["weather"]["version"] == "saved-weather-v2"
    assert result["content_sha256"] == digest(result["basis"])
    assert result["content_sha256"] == "5f2a50476a1c7a76df4c2bf7616903a1267ac642b14191644bfb75a1136a934d"
    assert "comparison_reference" not in result and "comparison" not in result["summary"]


def test_reference_context_cannot_be_requested_for_current_report_bounds(tmp_path):
    from huahai_iot_farm import quality_report_facts as facts
    from huahai_iot_farm.repository import FarmError

    with pytest.raises(FarmError, match="冻结方案"):
        facts.extract(object(), report(), {}, tmp_path, selected_window="REFERENCE")
    assert not list(tmp_path.iterdir())


def test_one_segment_each_side_pairs_real_identity_despite_derived_ids(monkeypatch):
    from huahai_iot_farm import quality_report_facts as facts
    from huahai_iot_farm.quality_report_comparison_snapshot import attach_comparison

    a, b = minimal_snapshot(), minimal_snapshot(START - timedelta(days=3), "3")
    b["summary"]["monitoring"]["channels"][0]["key"] = "different-derived-period-id"
    b["summary"]["monitoring"]["channels"][0]["deployment_period"] = "different-derived-period-id"
    monkeypatch.setattr(facts, "extract", lambda *args, **kwargs: b)
    result = attach_comparison(None, report(), {"data_cutoff_at": a["data_cutoff_at"]}, a, "unused")
    item = result["summary"]["comparison"]["water"][0]
    assert item["state"] == "MATCHED" and item["differences"]["mean"] == "2"


def test_multiple_same_identity_segments_are_unpaired_not_summed_or_first_selected(monkeypatch):
    from huahai_iot_farm import quality_report_facts as facts
    from huahai_iot_farm.quality_report_comparison_snapshot import attach_comparison

    a, b = minimal_snapshot(), minimal_snapshot(START - timedelta(days=3), "3")
    second = deepcopy(a["summary"]["monitoring"]["channels"][0])
    second.update(key="other-config", config_revision=2)
    a["summary"]["monitoring"]["channels"].append(second)
    monkeypatch.setattr(facts, "extract", lambda *args, **kwargs: b)
    result = attach_comparison(None, report(), {"data_cutoff_at": a["data_cutoff_at"]}, a, "unused")
    items = result["summary"]["comparison"]["water"]
    assert len(items) == 3 and all(item["state"] == "UNPAIRED" for item in items)
    assert all(not item["differences"] for item in items)


def test_environment_raw_only_modes_do_not_become_numeric_differences(monkeypatch):
    from huahai_iot_farm import quality_report_facts as facts
    from huahai_iot_farm.quality_report_comparison_snapshot import attach_comparison

    a, b = minimal_snapshot(), minimal_snapshot(START - timedelta(days=3))
    for snapshot, at in ((a, START), (b, START - timedelta(days=3))):
        analysis = ObservedWeatherAnalysis(
            STATION, "Asia/Shanghai", at, at + timedelta(days=1), comparison=True
        )
        value = environment(at)
        value["frozen"].update(metric_code=41117, unit="mm", metric_unit="mm")
        analysis.add(value)
        snapshot["summary"]["weather"]["observed"]["stations"] = [
            {"station_id": STATION, **analysis.finish()}
        ]
    monkeypatch.setattr(facts, "extract", lambda *args, **kwargs: b)
    output = attach_comparison(None, report(), {"data_cutoff_at": a["data_cutoff_at"]}, a, "unused")[
        "summary"
    ]["comparison"]
    row = output["environment"][0]
    assert row["state"] == "RAW_ONLY" and not row["differences"]
    assert row["current"]["last_value"] == "5" and row["reference"]["last_value"] == "5"


@pytest.mark.parametrize(
    "a_test,b_test,expected", [(False, True, True), (True, False, True), (False, False, False)]
)
def test_either_side_synthetic_marks_whole_comparison_without_mutating_source(
    monkeypatch, a_test, b_test, expected
):
    from huahai_iot_farm import quality_report_facts as facts
    from huahai_iot_farm.quality_report_comparison_snapshot import attach_comparison

    a, b = minimal_snapshot(), minimal_snapshot(START - timedelta(days=3))
    a["summary"]["test_only"] = a_test
    b["summary"]["test_only"] = b_test
    monkeypatch.setattr(facts, "extract", lambda *args, **kwargs: b)
    result = attach_comparison(None, report(), {"data_cutoff_at": a["data_cutoff_at"]}, a, "unused")
    assert result["summary"]["test_only"] is expected
    assert a["summary"]["test_only"] is a_test and b["summary"]["test_only"] is b_test


@pytest.mark.parametrize("side", ["a", "b"])
@pytest.mark.parametrize("flag", [None, 0, 1, "false"])
def test_missing_or_non_boolean_source_truth_is_not_treated_as_real(monkeypatch, side, flag):
    from huahai_iot_farm import quality_report_facts as facts
    from huahai_iot_farm.quality_report_comparison_snapshot import attach_comparison
    from huahai_iot_farm.repository import FarmError

    a, b = minimal_snapshot(), minimal_snapshot(START - timedelta(days=3))
    selected = a if side == "a" else b
    if flag is None:
        selected["summary"].pop("test_only")
    else:
        selected["summary"]["test_only"] = flag
    monkeypatch.setattr(facts, "extract", lambda *args, **kwargs: b)
    with pytest.raises(FarmError, match="来源性质"):
        attach_comparison(None, report(), {"data_cutoff_at": a["data_cutoff_at"]}, a, "unused")
