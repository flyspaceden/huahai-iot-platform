"""回放只重建可证明历史；合成资料不是真实阈值或硬件验收。"""

from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from huahai_iot_farm import alert_rule_history as h
from huahai_iot_farm.repository import FarmError

UNIT, OTHER, STATION, RULE, ENTRY, FISH, FRY, ADULT, BASELINE = map(str, (uuid4() for _ in range(9)))


def at(day, hour=0):
    return datetime(2026, 10, day, hour, tzinfo=UTC).isoformat()


def definition(**changes):
    return {
        "title": "合成规则",
        "unit_ids": [UNIT],
        "species_ids": [FISH],
        "standard_ids": [],
        "condition": {
            "op": "compare",
            "source": "WATER",
            "metric_code": 41206,
            "statistic": "LATEST",
            "comparison": "LT",
            "value": "4",
        },
        "severity": "WARNING",
        "sustain_seconds": 60,
        "recovery_seconds": 60,
        "stale_after_seconds": 3600,
        **changes,
    }


def rule(version, day, *, status="ENABLED", active=None, effective=None, **changes):
    return {
        "rule_id": RULE,
        "version": version,
        "status": status,
        "active_version": version if active is None and status == "ENABLED" else active,
        "changed_at": at(day),
        "effective_at": effective or at(day) if status == "ENABLED" else None,
        "definition": definition(**changes),
        "metric_bindings": [{"synthetic": version}],
    }


def stage(standard, day, *, recorded=15, precision="INSTANT", protection_version=1, **changes):
    return {
        "unit_id": UNIT,
        "entry_id": ENTRY,
        "change_id": str(uuid4()),
        "version": 1,
        "operation": "CREATE",
        "standard_id": standard,
        "active": True,
        "precision": precision,
        "effective_at": at(day) if precision == "INSTANT" else None,
        "actual_date": f"2026-10-{day:02d}" if precision == "DATE_ONLY" else None,
        "lower_bound": at(day),
        "upper_bound": at(day + (precision == "DATE_ONLY")),
        "recorded_at": at(recorded),
        "review_state": "PENDING",
        "provenance": {},
        "protection_version": protection_version,
        **changes,
    }


def profile(standard, name, version=1, lower="4"):
    return {
        "standard_id": standard,
        "species_id": FISH,
        "species_name": "合成鱼",
        "stage_name": name,
        "version": version,
        "limits": [{"metric_code": 41206, "lower": lower}],
    }


def bundle():
    initial, adult = stage(FRY, 1, recorded=1), stage(ADULT, 9, protection_version=2)
    entry = {
        "entry_id": ENTRY,
        "species_id": FISH,
        "species_name": "合成鱼",
        "origin": "MANUAL",
        "source_label": "人工来源",
        "active": True,
    }
    return {
        "unit_id": UNIT,
        "station_id": STATION,
        "rule_id": RULE,
        "start_at": at(10),
        "end_at": at(11),
        "truncated": [],
        "rows": {
            "rules": [rule(1, 1)],
            "standards": [
                {
                    "version": 1,
                    "changed_at": at(1),
                    "standards": [profile(FRY, "小阶段"), profile(ADULT, "大阶段")],
                },
                {
                    "version": 2,
                    "changed_at": at(15),
                    "standards": [profile(FRY, "小阶段", 2, "8"), profile(ADULT, "大阶段", 2, "9")],
                },
            ],
            "stages": [initial, adult],
            "baselines": [],
            "weather": [],
            "production": [],
            "cycles": [],
            "protection": [
                {
                    "version": 1,
                    "changed_at": at(1),
                    "cycle_id": None,
                    "entries": [
                        {
                            **entry,
                            "standard_id": FRY,
                            "stage_change_ids": [{"change_id": initial["change_id"], "version": 1}],
                        }
                    ],
                },
                {
                    "version": 2,
                    "changed_at": at(15),
                    "cycle_id": None,
                    "entries": [
                        {
                            **entry,
                            "standard_id": ADULT,
                            "stage_change_ids": [{"change_id": adult["change_id"], "version": 1}],
                        }
                    ],
                },
            ],
        },
    }


def test_late_pending_actual_stage_replays_actual_date_but_uses_that_time_standard_version():
    data = bundle()
    before = deepcopy(data)
    context = h.context_at(data, at(10))
    assert context["state"] == "READY" and context["applicability"] == "TRUE"
    source = context["sources"][0]
    assert source["standard_id"] == ADULT and source["standard_version"] == 1
    assert source["late_recorded"] and source["unreviewed"]
    assert context["standards"]["version"] == 1 and data == before
    assert h.context_at(data, at(16))["sources"][0]["standard_version"] == 2


def test_new_standard_created_after_replay_cannot_supply_missing_historical_thresholds():
    data = bundle()
    data["rows"]["standards"][0]["standards"] = [profile(FRY, "小阶段")]
    value = h.context_at(data, at(10))
    assert value["state"] == "UNKNOWN"
    assert any(issue["code"] == "STAGE_STANDARD_HISTORY_MISSING" for issue in value["missing"])
    assert value["sources"][0]["standard_version"] is None


def test_enabled_rule_draft_save_does_not_replace_active_definition_and_disable_is_explicit():
    data = bundle()
    data["rows"]["rules"] = [
        rule(1, 1),
        rule(2, 5, active=1, effective=at(1), title="尚未生效的新草稿"),
        rule(3, 7, status="DISABLED"),
        rule(4, 9, title="重新启用的新版本"),
    ]
    assert h.context_at(data, at(6))["definition"]["title"] == "合成规则"
    assert h.context_at(data, at(6))["rule_version"] == 1
    assert h.context_at(data, at(8))["state"] == "DISABLED"
    assert h.context_at(data, at(10))["rule_version"] == 4
    data["rows"]["rules"].pop(0)
    assert h.context_at(data, at(6))["missing"] == [{"code": "ACTIVE_RULE_VERSION_MISSING"}]


def test_date_only_is_unknown_during_day_and_today_becomes_known_by_recording_time():
    data = bundle()
    event = data["rows"]["stages"][1]
    event.update(precision="DATE_ONLY", effective_at=None, actual_date="2026-10-09", upper_bound=at(10))
    assert h.context_at(data, at(9, 11))["state"] == "UNKNOWN"
    assert h.context_at(data, at(10))["sources"][0]["standard_id"] == ADULT
    event["recorded_at"] = at(9, 12)
    assert h.context_at(data, at(9, 11))["state"] == "UNKNOWN"
    current = h.context_at(data, at(9, 12))
    assert current["state"] == "READY" and not current["sources"][0]["late_recorded"]
    assert at(9, 12) in h.version_edges(data)


def test_legacy_untimed_phase_barrier_is_not_replaced_with_changed_at_or_current_updated_at():
    data = bundle()
    data["rows"]["protection"][1]["entries"][0].pop("stage_change_ids")
    value = h.context_at(data, at(10))
    assert value["state"] == "UNKNOWN" and value["sources"][0]["resolution"] == "ACTUAL_TIME_REQUIRED"
    assert value["sources"][0]["untimed_protection_versions"] == [2]
    data["rows"]["stages"][1]["provenance"]["resolves_untimed"] = {
        "through_protection_version": 2,
        "standard_id": ADULT,
        "active": True,
    }
    assert h.context_at(data, at(10))["state"] == "READY"
    data["rows"]["stages"][1]["provenance"]["resolves_untimed"]["standard_id"] = FRY
    assert h.context_at(data, at(10))["state"] == "UNKNOWN"


def test_frozen_source_conflict_applies_to_selected_phase_not_latest_unrelated_protection():
    data = bundle()
    data["rows"]["protection"][1]["entries"][0]["source_issue"] = "SOURCE_STAGE_CONFLICT"
    assert h.context_at(data, at(10))["sources"][0]["resolution"] == "SOURCE_UNAVAILABLE"
    # 早期阶段的当时证据没有这个冲突，不能套最新冲突。
    assert h.context_at(data, at(2))["state"] == "READY"


def test_fixed_baseline_version_must_be_confirmed_by_replay_time_and_match_pond_point_metric():
    data = bundle()
    leaf = data["rows"]["rules"][0]["definition"]["condition"]
    leaf.update(statistic="DEVIATION_PERCENT", baseline_id=BASELINE, baseline_version=2, point_id="probe-a")
    baseline = {
        "baseline_id": BASELINE,
        "version": 2,
        "status": "CONFIRMED",
        "unit_id": UNIT,
        "metric_code": 41206,
        "point_id": "probe-a",
        "value": "1000",
        "unit": "synthetic",
        "confirmed_at": at(8),
        "valid_from": at(1),
        "valid_until": at(20),
    }
    data["rows"]["baselines"] = [baseline, {**baseline, "version": 4, "value": "1100"}]
    assert h.context_at(data, at(10))["baseline_versions"][BASELINE + ":2"]["value"] == "1000"
    for patch in (
        {"confirmed_at": at(15)},
        {"unit_id": OTHER},
        {"point_id": "probe-b"},
        {"status": "CANDIDATE"},
        {"valid_until": at(10)},
    ):
        data["rows"]["baselines"][0] = {**baseline, **patch}
        assert h.context_at(data, at(10))["state"] == "UNKNOWN"


def test_weather_uses_historical_binding_and_absence_before_configuration_is_unknown():
    data = bundle()
    data["rows"]["rules"][0]["definition"]["condition"]["source"] = "WEATHER_FORECAST"
    data["rows"]["rules"][0]["definition"]["condition"].update(
        statistic="MAX",
        forecast_hours=24,
        window_seconds=86400,
        minimum_samples=2,
        max_gap_seconds=3600,
        minimum_coverage_percent="90",
    )
    data["rows"]["weather"] = [
        {
            "version": 1,
            "updated_at": at(5),
            "provider": "TENCENT_LOCATION",
            "observed_point_ids": ["old-point"],
        },
        {"version": 2, "updated_at": at(15), "provider": None, "observed_point_ids": ["new-point"]},
    ]
    assert h.context_at(data, at(10))["weather_source"]["version"] == 1
    assert h.context_at(data, at(16))["state"] == "UNKNOWN"
    assert h.context_at(data, at(2))["state"] == "UNKNOWN"


def test_real_source_presence_uses_corrected_inbound_and_cycle_bounds_without_quantities():
    data = bundle()
    record, cycle = str(uuid4()), str(uuid4())
    for version in data["rows"]["protection"]:
        version["cycle_id"] = cycle
        version["entries"][0].update(origin="PRODUCTION", source_record_id=record)
    data["rows"]["cycles"] = [
        {"cycle_id": cycle, "opened_at": at(3), "closed_at": at(12), "state": "CLOSED", "version": 4}
    ]
    fact = {"record_id": record, "operation": "CORRECT", "occurred_at": at(4), "is_inbound": True}
    data["rows"]["production"] = [fact]
    assert h.context_at(data, at(2))["sources"] == []
    assert h.context_at(data, at(3))["sources"] == []
    assert h.context_at(data, at(10))["state"] == "READY"
    assert h.context_at(data, at(12))["sources"] == []
    fact["operation"] = "VOID"
    assert h.context_at(data, at(10))["state"] == "UNKNOWN"


def test_carry_proves_only_configuration_basis_never_uses_prior_event_state_or_fake_inputs():
    data = bundle()
    data["prior_event_state"] = {"active": True, "bad_since": at(1)}
    value = h.carry_basis(data, at(10))
    assert value["state"] == "VERSION_BASIS_READY" and value["requires_input_proof"] is True
    assert value["proof_start_at"] == at(9) and value["may_have_started_before_range"]
    assert "bad_since" not in str(value) and "active" not in value
    data["truncated"] = ["stages"]
    assert h.carry_basis(data, at(10))["state"] == "UNKNOWN"
    assert h.context_at(data, at(10))["missing"][0]["code"] == "TRUNCATED"


class HistoryTx:
    org = str(uuid4())

    def __init__(self, data):
        self.data, self.calls, self.rights, self.allowed = data, [], {h.SIMULATE}, UNIT

    def membership(self):
        return {"version": 1}

    def is_company_permission_owner(self):
        return False

    def require(self, code):
        if code not in self.rights:
            raise FarmError("SCOPE_FORBIDDEN", code, 403)

    def resource(self, kind, value):
        if str(value) != self.allowed:
            raise FarmError("RESOURCE_NOT_FOUND", "not found", 404)
        return {"station_id": STATION, "unit_type": "POND"}

    def one(self, sql, params=()):
        self.calls.append((sql, params))
        return {"rule_id": RULE} if params[-1] == RULE else None

    def all(self, sql, params=()):
        self.calls.append((sql, params))
        for table, family in {"alert_point_profile_changes": "point_profiles", "unit_point_bindings": "point_bindings"}.items():
            if table in sql:
                return deepcopy(self.data["rows"].get(family, []))
        for table, family in {
            "company_alert_rule_versions": "rules",
            "pond_species_alert_versions": "protection",
            "pond_source_stage_changes": "stages",
            "species_alert_standard_versions": "standards",
            "alert_baseline_versions": "baselines",
            "alert_weather_source_versions": "weather",
            "FROM farm.unit_cycles": "cycles",
            "FROM farm.business_records": "production",
        }.items():
            if table in sql:
                return deepcopy(self.data["rows"][family])
        raise AssertionError(sql)


def test_load_is_readonly_current_scoped_and_projects_multitarget_definitions_to_one_pond():
    data = bundle()
    data["rows"]["rules"][0]["definition"]["unit_ids"] = [UNIT, OTHER]
    data["rows"]["rules"].append(rule(2, 15, unit_ids=[OTHER], title="别塘私密标题"))
    tx = HistoryTx(data)
    value = h.load_history(tx, UNIT, at(10), at(11), rule_id=RULE)
    assert value["rows"]["rules"][0]["definition"]["unit_ids"] == [UNIT]
    assert value["rows"]["rules"][1]["definition"] is None
    assert value["rows"]["rules"][1]["metric_bindings"] is None
    assert "别塘私密标题" not in str(value) and value["input_family"] == ["WATER"]
    assert all(sql.lstrip().startswith("SELECT") for sql, _ in tx.calls)
    tx.rights = set()
    with pytest.raises(FarmError) as denied:
        h.load_history(tx, UNIT, at(10), at(11), rule_id=RULE)
    assert denied.value.code == "SCOPE_FORBIDDEN"
    tx.rights = {h.SIMULATE}
    with pytest.raises(FarmError):
        h.load_history(tx, OTHER, at(10), at(11), rule_id=RULE)
    with pytest.raises(FarmError):
        h.load_history(tx, UNIT, at(10), at(11), rule_id=str(uuid4()))


def test_row_and_byte_caps_are_explicit_unknown_not_silent_partial_history(monkeypatch):
    data = bundle()
    tx = HistoryTx(data)
    monkeypatch.setattr(h, "MAX_ROWS", 1)
    value = h.load_history(tx, UNIT, at(10), at(11), rule_id=RULE)
    assert value["truncated"] and h.context_at(value, at(10))["state"] == "UNKNOWN"
    monkeypatch.setattr(h, "MAX_ROWS", 2000)
    monkeypatch.setattr(h, "MAX_SNAPSHOT_BYTES", 1)
    value = h.load_history(tx, UNIT, at(10), at(11), rule_id=RULE)
    assert value["rows"] == {} and "HISTORY_BYTES" in value["truncated"]


def test_actual_run_permission_is_used_not_an_invented_rule_simulate_action():
    from huahai_iot_farm.permissions import PERMISSION_CODES

    assert h.SIMULATE == "iot.alert_simulations.run" and h.SIMULATE in PERMISSION_CODES


def test_current_hypothesis_is_fixed_while_actual_sources_remain_historical_and_duration_starts_at_range():
    tx = HistoryTx(bundle())
    value = h.load_hypothesis_history(tx, UNIT, at(10), at(11), definition(title="当前新假设"))
    assert value["mode"] == "CURRENT_HYPOTHESIS" and value["rows"]["rules"] == []
    assert not any("company_alert_rule" in sql for sql, _ in tx.calls)
    context = h.context_at(value, at(10))
    assert context["state"] == "READY" and context["definition"]["title"] == "当前新假设"
    assert context["rule_version"] is None and context["sources"][0]["standard_version"] == 1
    assert context["effective_since"] == at(10)
    assert not h.carry_basis(value, at(10))["may_have_started_before_range"]
    with pytest.raises(ValueError):
        h.load_hypothesis_history(tx, UNIT, at(10), at(11), {"title": "未验证草稿"})


def test_unfiltered_rule_does_not_reset_clock_for_unrelated_stage_or_weather_versions():
    data = bundle()
    data["rows"]["rules"][0]["definition"]["species_ids"] = []
    data["rows"]["weather"] = [
        {"version": 1, "updated_at": at(5), "provider": None, "observed_point_ids": []},
        {"version": 2, "updated_at": at(15), "provider": "TENCENT_LOCATION", "observed_point_ids": []},
    ]
    before, after = h.context_at(data, at(10)), h.context_at(data, at(16))
    assert before["version_signature"] == after["version_signature"]
    assert before["effective_since"] == after["effective_since"] == at(1)


def test_rule_reassignment_does_not_leak_other_pond_definition_or_claim_missing_history():
    data = bundle()
    data["rows"]["rules"].append(rule(2, 9, unit_ids=[OTHER], title="别塘规则"))
    value = h.load_history(HistoryTx(data), UNIT, at(10), at(11), rule_id=RULE)
    current = h.context_at(value, at(10))
    assert current["state"] == "DISABLED" and current["reason_code"] == "RULE_NOT_ASSIGNED"
    assert "别塘规则" not in str(value) and "definition" not in current


def test_load_rechecks_permission_after_reading_and_never_returns_stale_authorized_bundle():
    tx = HistoryTx(bundle())
    calls = 0

    def membership():
        nonlocal calls
        calls += 1
        if calls == 2:
            tx.rights.clear()
        return {"version": calls}

    tx.membership = membership
    with pytest.raises(FarmError) as revoked:
        h.load_history(tx, UNIT, at(10), at(11), rule_id=RULE)
    assert revoked.value.code == "SCOPE_FORBIDDEN" and calls == 2


def test_only_hypothesis_can_use_later_confirmed_fixed_baseline_with_explicit_evidence():
    data = bundle()
    data["mode"] = "CURRENT_HYPOTHESIS"
    data["hypothesis"] = definition()
    data["hypothesis"]["condition"].update(
        statistic="DEVIATION_PERCENT", baseline_id=BASELINE, baseline_version=2
    )
    data["rows"]["baselines"] = [
        {
            "baseline_id": BASELINE,
            "version": 2,
            "status": "CONFIRMED",
            "unit_id": UNIT,
            "metric_code": 41206,
            "point_id": None,
            "value": "1000",
            "unit": "synthetic",
            "confirmed_at": at(15),
            "valid_from": at(1),
            "valid_until": at(20),
        }
    ]
    value = h.context_at(data, at(10))
    assert value["state"] == "READY" and value["effective_since"] == at(10)
    assert value["late_confirmed_baselines"] == [
        {
            "baseline_id": BASELINE,
            "version": 2,
            "confirmed_at": at(15),
            "reason_code": "LATE_CONFIRMED_HYPOTHESIS_BASELINE",
        }
    ]
    data["mode"] = "AS_WAS"
    data["rows"]["rules"][0]["definition"] = data["hypothesis"]
    assert h.context_at(data, at(10))["state"] == "UNKNOWN"
    data["mode"] = "CURRENT_HYPOTHESIS"
    data["rows"]["baselines"][0]["valid_from"] = at(11)
    assert h.context_at(data, at(10))["state"] == "UNKNOWN"


def test_unrelated_company_catalog_revision_does_not_reset_relevant_standard_clock():
    data = bundle()
    data["rows"]["standards"][1]["standards"] = deepcopy(data["rows"]["standards"][0]["standards"])
    data["rows"]["standards"][1]["standards"].append(profile(str(uuid4()), "别的鱼种配置"))
    before, after = h.context_at(data, at(10)), h.context_at(data, at(16))
    assert before["version_signature"] == after["version_signature"]
    assert before["effective_since"] == after["effective_since"] == at(9)


def test_input_families_come_from_actual_active_versions_not_future_or_unsaved_draft():
    data = bundle()
    forecast = {
        **definition()["condition"],
        "source": "WEATHER_FORECAST",
        "statistic": "MAX",
        "forecast_hours": 24,
        "window_seconds": 86400,
        "minimum_samples": 2,
        "max_gap_seconds": 3600,
        "minimum_coverage_percent": "90",
    }
    data["rows"]["rules"] += [
        rule(2, 5, active=1, effective=at(1), condition=forecast),
        rule(3, 15, condition=forecast),
    ]
    value = h.load_history(HistoryTx(data), UNIT, at(10), at(11), rule_id=RULE)
    assert value["input_family"] == ["WATER"]
    assert value["input_definitions"] == [data["rows"]["rules"][0]["definition"]]
    assert value["recommended_replay_start_at"] == datetime(2026, 10, 9, 23, 59, tzinfo=UTC).isoformat()


def test_future_effective_boundary_cannot_move_warmup_after_display_or_enable_future_inputs():
    data = bundle()
    data["rows"]["rules"][0]["effective_at"] = at(12)
    value = h.load_history(HistoryTx(data), UNIT, at(10), at(11), rule_id=RULE)
    assert value["recommended_replay_start_at"] == at(10)
    assert value["input_definitions"] == [] and value["input_family"] == []
    assert h.context_at(value, at(10))["state"] == "UNKNOWN"


def test_known_matching_source_is_not_blocked_or_clock_reset_by_unrelated_unknown_species():
    data = bundle()
    before = h.context_at(data, at(10))
    other = {
        "entry_id": str(uuid4()),
        "species_id": str(uuid4()),
        "origin": "MANUAL",
        "active": True,
        "standard_id": None,
        "species_name": "无关的合成鱼",
        "source_label": "未知阶段来源",
    }
    for version in data["rows"]["protection"]:
        version["entries"].append(deepcopy(other))
    after = h.context_at(data, at(10))
    assert after["applicability"] == "TRUE" and after["state"] == "UNKNOWN"
    assert any(issue.get("entry_id") == other["entry_id"] for issue in after["missing"])
    assert before["version_signature"] == after["version_signature"]
    assert before["effective_since"] == after["effective_since"]


def test_only_unproven_matching_source_is_unknown_even_if_its_stage_is_known():
    data = bundle()
    for version in data["rows"]["protection"]:
        version["entries"][0].update(origin="PRODUCTION", source_record_id=str(uuid4()))
    value = h.context_at(data, at(10))
    assert value["sources"][0]["resolution"] == "KNOWN"
    assert value["applicability"] == "UNKNOWN"
    assert any(issue["code"] == "SOURCE_HISTORY_UNPROVEN" for issue in value["missing"])
    data["rows"]["stages"] = []
    assert h.context_at(data, at(10))["applicability"] == "UNKNOWN"


def test_all_known_sources_outside_requested_species_are_definitely_not_applicable():
    data = bundle()
    data["rows"]["rules"][0]["definition"]["species_ids"] = [str(uuid4())]
    assert h.context_at(data, at(10))["applicability"] == "FALSE"


def test_report_point_history_keeps_position_proof_without_internal_control_or_actor_details():
    data = bundle()
    data["rows"]["point_profiles"] = [{"unit_id": UNIT, "point_id": "point", "change_id": "move", "version": 1,
        "operation": "CREATE", "actual_at": at(9), "recorded_at": at(15), "position_action": "MOVE", "position_epoch": "epoch",
        "measurement_role": "底层", "layer": "底层", "depth_m": "2", "changed_by": "private-actor", "reason": "private-note",
        "attribution_snapshot": {"managed": True, "resolution_state": "RESOLVED", "physical_asset_id": "physical", "effective_from": at(8),
                                 "node_id": "private-node", "control_generation": 99}}]
    value = h.load_history(HistoryTx(data), UNIT, at(10), at(11), rule_id=RULE)
    projected = value["rows"]["point_profiles"][0]
    assert projected["position_epoch"] == "epoch" and projected["attribution_snapshot"]["physical_asset_id"] == "physical"
    assert "changed_by" not in projected and "reason" not in projected
    assert "node_id" not in projected["attribution_snapshot"] and "control_generation" not in projected["attribution_snapshot"]
