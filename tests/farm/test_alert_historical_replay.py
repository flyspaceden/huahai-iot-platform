"""历史版本与区间前证明只重算合成输入，不借旧正式状态。"""

from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_alert_rule_center import NOW, UNIT, Tx, definition
from test_alert_simulation_clocks import STATION, actual, forecast_condition, forecast_rows

from huahai_iot.metric_catalog import build_snapshot, catalog_scope, legacy_snapshot
from huahai_iot_farm import alert_rule_center as c
from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.rule_engine import validate_definition


def stamp(seconds):
    return (NOW + timedelta(seconds=seconds)).isoformat()


def bundle(selected=None, *, mode="AS_WAS"):
    selected = validate_definition(selected or definition())
    codes = {row["metric_code"] for row in c.leaves(selected["condition"])}
    return {
        "unit_id": str(UNIT),
        "station_id": str(STATION),
        "rule_id": "synthetic",
        "start_at": stamp(0),
        "end_at": stamp(120),
        "mode": mode,
        "hypothesis": selected,
        "truncated": [],
        "rows": {
            "rules": [
                {
                    "version": 1,
                    "status": "ENABLED",
                    "active_version": 1,
                    "definition": selected,
                    "effective_at": stamp(-3600),
                    "changed_at": stamp(-3600),
                    "metric_bindings": [legacy_snapshot().get(code).freeze() for code in codes],
                }
            ],
            "protection": [],
            "stages": [],
            "standards": [],
            "baselines": [],
            "weather": [],
            "cycles": [],
            "production": [],
        },
    }


def replay(data, rows, *, warmup=None, end=120):
    selected = data["hypothesis"]
    return c._simulation_replay(
        selected,
        rows,
        start_at=NOW,
        end_at=NOW + timedelta(seconds=end),
        unit_id=UNIT,
        truncated=False,
        baselines={},
        unavailable_sources=set(),
        budget={"evaluations": 0, "segments": 0},
        history_bundle=data,
        replay_start_at=NOW + timedelta(seconds=warmup) if warmup is not None else None,
    )


def test_actual_version_change_restarts_duration_and_never_borrows_old_pending_or_water_clock():
    data = bundle(definition(sustain_seconds=60, stale_after_seconds=3600))
    data["rows"]["rules"].append(
        {
            **deepcopy(data["rows"]["rules"][0]),
            "version": 2,
            "active_version": 2,
            "changed_at": stamp(30),
            "effective_at": stamp(30),
        }
    )
    result, segments, _ = replay(data, [actual(NOW + timedelta(seconds=t)) for t in (0, 30, 60, 90)])
    assert segments == [{"action": "OPEN", "at": NOW + timedelta(seconds=90)}]
    assert result["history_context"]["rule_version"] == 2
    _, segments, _ = replay(data, [actual(NOW)])
    assert segments == []


def test_real_warmup_proves_active_before_range_without_outputting_hidden_changes():
    data = bundle(definition(sustain_seconds=60, stale_after_seconds=3600))
    result, segments, _ = replay(
        data, [actual(NOW + timedelta(seconds=t)) for t in (-120, -90, -60, -30, 0)], warmup=-120
    )
    assert segments == [] and result["interval_initial_state"]["state"] == "ACTIVE"
    assert result["interval_initial_state"]["started_before_interval"] is True
    assert result["interval_initial_state"]["proof_at"] == stamp(-60)
    assert result["context_segments"][0]["start_at"] == stamp(0)


def test_one_old_measurement_cannot_prove_initial_state_or_advance_sustain_with_wall_clock():
    data = bundle(definition(sustain_seconds=60, stale_after_seconds=3600))
    data["prior_formal_state"] = {"active": True, "bad_since": stamp(-1000)}
    result, segments, _ = replay(data, [actual(NOW - timedelta(seconds=120))], warmup=-120)
    assert segments == [] and result["truth"] == "TRUE"
    assert result["interval_initial_state"]["state"] == "UNKNOWN"
    assert result["interval_initial_state"]["started_before_interval"] is False


def test_unknown_gap_does_not_fake_recovery_or_prove_initial_state():
    data = bundle(definition(sustain_seconds=60, recovery_seconds=60, stale_after_seconds=3600))
    rows = [actual(NOW + timedelta(seconds=t)) for t in (-120, -90, -60)]
    rows += [{**actual(NOW - timedelta(seconds=30)), "quality": "BAD"}]
    rows += [actual(NOW + timedelta(seconds=t), value="8") for t in (0, 30, 60)]
    result, segments, _ = replay(data, rows, warmup=-120)
    assert result["interval_initial_state"]["state"] == "UNKNOWN"
    assert segments == [{"action": "RECOVER", "at": NOW + timedelta(seconds=60)}]


def test_disable_and_missing_actual_applicability_do_not_emit_recover():
    data = bundle(definition(sustain_seconds=0, stale_after_seconds=3600))
    data["rows"]["rules"].append(
        {
            **deepcopy(data["rows"]["rules"][0]),
            "version": 2,
            "status": "DISABLED",
            "active_version": None,
            "effective_at": None,
            "changed_at": stamp(30),
        }
    )
    result, segments, _ = replay(data, [actual(NOW)])
    assert segments == [{"action": "OPEN", "at": NOW}]
    assert result["truth"] == "UNKNOWN" and result["history_context"]["state"] == "DISABLED"
    assert any(row["state"] == "DISABLED" for row in result["context_segments"])
    data = bundle(definition(species_ids=[str(UNIT)], sustain_seconds=0))
    data["rows"]["protection"] = [
        {
            "version": 1,
            "changed_at": stamp(-3600),
            "cycle_id": None,
            "entries": [
                {"entry_id": "unknown-stage", "species_id": str(UNIT), "origin": "MANUAL", "active": True}
            ],
        }
    ]
    result, segments, _ = replay(data, [actual(NOW)])
    assert result["truth"] == "UNKNOWN" and segments == []


def test_or_true_water_survives_missing_forecast_binding_and_missing_baseline_leaf():
    water = definition()["condition"]
    for other in (
        forecast_condition(),
        {**water, "statistic": "DEVIATION_PERCENT", "baseline_id": str(UNIT), "baseline_version": 2},
    ):
        selected = definition(
            condition={"op": "any", "alignment_seconds": 60, "conditions": [water, other]},
            sustain_seconds=0,
            stale_after_seconds=3600,
        )
        result, segments, _ = replay(bundle(selected), [actual(NOW)])
        assert result["truth"] == "TRUE" and segments == [{"action": "OPEN", "at": NOW}]
        assert result["history_context"]["state"] == "UNKNOWN"


def test_forecast_batches_follow_historical_source_version_not_latest_or_mixed_versions():
    selected = definition(condition=forecast_condition(), sustain_seconds=0, stale_after_seconds=3600)
    data = bundle(selected)
    data["rows"]["weather"] = [
        {"version": 1, "provider": "TENCENT_LOCATION", "updated_at": stamp(-3600), "observed_point_ids": []},
        {"version": 2, "provider": "TENCENT_LOCATION", "updated_at": stamp(30), "observed_point_ids": []},
    ]
    first = [{**row, "source_version": 1, "station_id": str(STATION)} for row in forecast_rows()]
    second = [
        {**row, "source_version": 2, "station_id": str(STATION), "issued_at": stamp(30)}
        for row in forecast_rows(value="20")
    ]
    result, segments, _ = replay(data, [*first, *second])
    assert result["truth"] == "FALSE" and segments == [{"action": "OPEN", "at": NOW}]
    assert {row["source_version"] for row in result["source_versions"]} == {2}


def dynamic_row(status="ACTIVE"):
    return {
        "code": 41255,
        "name": "历史合成指标",
        "unit": "synthetic",
        "value_type": "NUMBER",
        "registry_status": status,
        "version_id": str(UNIT),
        "version_no": 1,
        "metadata": {
            "execution_contract": {
                "measurement_object": "SYNTHETIC",
                "measurement_basis": "TEST_ONLY",
                "source_family": "WATER",
                "wire_schema": "HH-MQTT-v2",
                "decoder": "MODBUS_RTU_NUMERIC_V1",
            }
        },
    }


def test_as_was_restores_full_historical_binding_after_deprecation_without_mutating_current_catalog():
    old = build_snapshot([dynamic_row()])
    current = build_snapshot([dynamic_row("DEPRECATED")])
    selected = definition(sustain_seconds=0)
    selected["condition"]["metric_code"] = 41255
    selected = validate_definition(selected)
    data = bundle()
    data["hypothesis"] = selected
    data["rows"]["rules"][0].update(definition=selected, metric_bindings=[old.get(41255).freeze()])
    row = {**actual(NOW), "metric_code": 41255, "metric_binding": old.get(41255).freeze()}
    with catalog_scope(current):
        result, segments, _ = replay(data, [row])
        assert result["truth"] == "TRUE" and segments == [{"action": "OPEN", "at": NOW}]
        assert current.get_metric(41255) is None
        data["mode"] = "CURRENT_HYPOTHESIS"
        result, segments, _ = replay(data, [row])
        assert result["truth"] == "UNKNOWN" and segments == []


def test_missing_or_bad_historical_binding_does_not_fallback_to_current_or_legacy():
    for refs in ([], [{"metric_code": 41206, "metric_name": "伪造历史"}]):
        data = bundle(definition(sustain_seconds=0))
        data["rows"]["rules"][0]["metric_bindings"] = refs
        result, segments, _ = replay(data, [actual(NOW)])
        assert result["truth"] == "UNKNOWN" and segments == []
        assert result["metric_binding_issues"]


def test_activation_history_freezes_normalized_execution_and_draft_history_keeps_draft():
    tx, raw, normalized = Tx(), definition(title=" 原稿 "), validate_definition(definition(title="正式标题"))
    row = {
        "rule_id": UNIT,
        "version": 2,
        "status": "ENABLED",
        "active_version": 2,
        "draft_definition": raw,
        "active_definition": normalized,
        "draft_metric_bindings": [{"draft": True}],
        "active_metric_bindings": [{"active": True}],
        "effective_at": NOW,
    }
    before = deepcopy(row)
    c._history(tx, row, SimpleNamespace(reason="正式生效"), {"revision_id": UNIT})
    saved = tx.writes[0][1]
    assert saved["definition"].obj == normalized and saved["metric_bindings"].obj == [{"active": True}]
    assert row == before
    tx.writes.clear()
    c._history(tx, {**row, "version": 3}, SimpleNamespace(reason="只改草稿"), {"revision_id": UNIT})
    assert tx.writes[0][1]["definition"].obj == raw


def test_old_incomplete_active_history_is_unknown_without_defaulting_required_parameters():
    data = bundle()
    data["rows"]["rules"][0]["definition"].pop("sustain_seconds")
    result, segments, _ = replay(data, [actual(NOW)])
    assert result["truth"] == "UNKNOWN" and segments == []
    assert result["history_context"]["missing"] == [{"code": "RULE_HISTORY_UNPROVEN"}]
    data = bundle()
    leaf = deepcopy(data["rows"]["rules"][0]["definition"]["condition"])
    data["rows"]["rules"][0]["definition"]["condition"] = {"op": "any", "conditions": [leaf, leaf]}
    result, segments, _ = replay(data, [actual(NOW)])
    assert result["truth"] == "UNKNOWN" and segments == []


def test_hypothesis_late_confirmed_baseline_is_explicit_and_as_was_keeps_leaf_unknown():
    selected = definition(sustain_seconds=0)
    selected["condition"].update(
        statistic="DEVIATION_PERCENT", comparison="GT", value="10", baseline_id=str(UNIT), baseline_version=2
    )
    data = bundle(selected, mode="CURRENT_HYPOTHESIS")
    data["rows"]["baselines"] = [
        {
            "baseline_id": str(UNIT),
            "version": 2,
            "status": "CONFIRMED",
            "unit_id": str(UNIT),
            "metric_code": 41206,
            "point_id": None,
            "value": "10",
            "unit": "mg/L",
            "confirmed_at": stamp(3600),
            "valid_from": stamp(-86400),
            "valid_until": stamp(86400),
        }
    ]
    result, segments, _ = replay(data, [actual(NOW, "12")])
    assert result["truth"] == "TRUE" and segments == [{"action": "OPEN", "at": NOW}]
    assert result["late_confirmed_baselines"][0]["reason_code"] == "LATE_CONFIRMED_HYPOTHESIS_BASELINE"
    data["mode"] = "AS_WAS"
    result, segments, _ = replay(data, [actual(NOW, "12")])
    assert result["truth"] == "UNKNOWN" and segments == []


@pytest.mark.parametrize(
    "case", ["expires", "unused", "before_interval", "not_late", "confirmation_boundary"]
)
def test_late_baseline_usage_survives_final_expiry_only_when_used_in_display_interval(case):
    selected = definition(sustain_seconds=0, stale_after_seconds=3600)
    selected["condition"].update(
        statistic="DEVIATION_PERCENT", comparison="GT", value="10", baseline_id=str(UNIT), baseline_version=2
    )
    data = bundle(selected, mode="CURRENT_HYPOTHESIS")
    data["rows"]["baselines"] = [
        {
            "baseline_id": str(UNIT),
            "version": 2,
            "status": "CONFIRMED",
            "unit_id": str(UNIT),
            "metric_code": 41206,
            "point_id": None,
            "value": "10",
            "unit": "mg/L",
            "confirmed_at": stamp(
                -3600 if case == "not_late" else 30 if case == "confirmation_boundary" else 3600
            ),
            "valid_from": stamp(-86400),
            "valid_until": stamp(
                -60 if case == "before_interval" else 3600 if case == "confirmation_boundary" else 60
            ),
        }
    ]
    rows, warmup = [actual(NOW, "12")], None
    if case == "unused":
        rows = []
    elif case == "before_interval":
        data["start_at"] = stamp(-120)
        rows, warmup = [actual(NOW - timedelta(seconds=120), "12")], -120
    result, segments, _ = replay(data, rows, warmup=warmup, end=30 if case == "unused" else 120)
    assert result["truth"] == ("TRUE" if case == "confirmation_boundary" else "UNKNOWN")
    assert bool(result["history_context"]["late_confirmed_baselines"]) is (case == "unused")
    flags = result["late_confirmed_baselines"]
    segment_flags = [row["late_confirmed_baselines"] for row in result["context_segments"]]
    if case in {"expires", "confirmation_boundary"}:
        if case == "expires":
            assert segments == [{"action": "OPEN", "at": NOW}]
        assert len(flags) == 1 and flags[0]["baseline_id"] == str(UNIT) and flags[0]["version"] == 2
        assert segment_flags[0] == flags and segment_flags[-1] == []
        if case == "confirmation_boundary":
            assert result["context_segments"][-1]["start_at"] == stamp(30)
    else:
        assert flags == [] and all(value == [] for value in segment_flags)


def test_bad_forecast_ref_is_leaf_unknown_while_valid_water_or_remains_true():
    selected = definition(
        sustain_seconds=0,
        condition={
            "op": "any",
            "alignment_seconds": 60,
            "conditions": [definition()["condition"], forecast_condition()],
        },
    )
    data = bundle(selected)
    data["rows"]["rules"][0]["metric_bindings"] = [
        legacy_snapshot().get(41206).freeze(),
        {"metric_code": 41101},
    ]
    data["rows"]["weather"] = [
        {"version": 1, "provider": "TENCENT_LOCATION", "updated_at": stamp(-3600), "observed_point_ids": []}
    ]
    rows = [{**row, "source_version": 1, "station_id": str(STATION)} for row in forecast_rows()]
    result, segments, _ = replay(data, [actual(NOW), *rows])
    assert result["truth"] == "TRUE" and segments == [{"action": "OPEN", "at": NOW}]
    assert result["metric_binding_issues"]
    result, segments, _ = replay(data, [actual(NOW, "8"), *rows])
    assert result["truth"] == "UNKNOWN" and segments == []


def test_forecast_version_bool_and_other_station_cannot_enter_historical_source():
    selected = definition(condition=forecast_condition(), sustain_seconds=0, stale_after_seconds=3600)
    data = bundle(selected)
    data["rows"]["weather"] = [
        {"version": 1, "provider": "TENCENT_LOCATION", "updated_at": stamp(-3600), "observed_point_ids": []}
    ]
    for patch in (
        {"source_version": True, "station_id": str(STATION)},
        {"source_version": 1, "station_id": "other-station"},
    ):
        result, segments, _ = replay(data, [{**row, **patch} for row in forecast_rows()])
        assert result["truth"] == "UNKNOWN" and segments == []


def test_history_context_report_rows_count_toward_same_segment_cap(monkeypatch):
    data = bundle(definition(sustain_seconds=0, recovery_seconds=60))
    monkeypatch.setattr(c, "MAX_SIMULATION_SEGMENTS", 2)
    with pytest.raises(FarmError) as limit:
        replay(data, [actual(NOW), actual(NOW + timedelta(seconds=30), "8")])
    assert limit.value.code == "VALIDATION_FAILED" and "时段过多" in limit.value.message


def test_internal_warmup_is_bounded_even_before_evaluation_heap_is_built():
    with pytest.raises(FarmError) as invalid:
        replay(bundle(), [], warmup=-15 * 86400)
    assert invalid.value.code == "VALIDATION_FAILED"


def test_fixed_baseline_point_uses_actual_input_when_leaf_has_no_point_filter():
    selected = definition(sustain_seconds=0)
    selected["condition"].update(
        statistic="DEVIATION_PERCENT", comparison="GT", value="10", baseline_id=str(UNIT), baseline_version=2
    )
    data = bundle(selected)
    data["rows"]["baselines"] = [
        {
            "baseline_id": str(UNIT),
            "version": 2,
            "status": "CONFIRMED",
            "unit_id": str(UNIT),
            "metric_code": 41206,
            "point_id": "water",
            "value": "10",
            "unit": "mg/L",
            "confirmed_at": stamp(-3600),
            "valid_from": stamp(-86400),
            "valid_until": stamp(86400),
        }
    ]
    result, segments, _ = replay(data, [actual(NOW, "12")])
    assert result["truth"] == "TRUE" and segments == [{"action": "OPEN", "at": NOW}]
    result, segments, _ = replay(data, [{**actual(NOW, "12"), "point_id": "other"}])
    assert result["truth"] == "UNKNOWN" and segments == []
    data["rows"]["rules"][0]["definition"]["condition"]["point_id"] = "other"
    result, segments, _ = replay(data, [{**actual(NOW, "12"), "point_id": "other"}])
    assert result["truth"] == "UNKNOWN" and segments == []
    data["rows"]["baselines"][0]["point_id"] = None
    result, segments, _ = replay(data, [{**actual(NOW, "12"), "point_id": "other"}])
    assert result["truth"] == "UNKNOWN" and segments == []


def test_unrelated_unknown_species_arrival_does_not_block_matching_rule_or_restart_duration():
    from uuid import uuid4

    from test_alert_rule_history import bundle as phase_bundle

    data = phase_bundle()
    data["rows"]["rules"][0]["metric_bindings"] = [legacy_snapshot().get(41206).freeze()]
    start = c.pond_alerts.instant(data["start_at"])
    other_record = str(uuid4())
    other = {
        "entry_id": str(uuid4()),
        "species_id": str(uuid4()),
        "origin": "PRODUCTION",
        "active": True,
        "source_record_id": other_record,
        "species_name": "其他合成鱼",
        "standard_id": None,
    }
    for version in data["rows"]["protection"]:
        version["entries"].append(dict(other))
    data["rows"]["production"] = [
        {
            "record_id": other_record,
            "operation": "CREATE",
            "is_inbound": True,
            "occurred_at": (start + timedelta(seconds=30)).isoformat(),
        }
    ]
    rows = [
        {**actual(start + timedelta(seconds=seconds)), "unit_id": data["unit_id"]} for seconds in (0, 30, 60)
    ]
    result, segments, _ = c._simulation_replay(
        data["rows"]["rules"][0]["definition"],
        rows,
        start_at=start,
        end_at=start + timedelta(seconds=120),
        unit_id=data["unit_id"],
        truncated=False,
        baselines={},
        unavailable_sources=set(),
        budget={"evaluations": 0, "segments": 0},
        history_bundle=data,
    )
    assert result["truth"] == "TRUE" and result["history_context"]["applicability"] == "TRUE"
    assert result["history_context"]["state"] == "UNKNOWN"
    assert segments == [{"action": "OPEN", "at": start + timedelta(seconds=60)}]
