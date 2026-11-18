"""当前假设试算的有界评价时钟；只用合成事实和假事务。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_alert_rule_center import NOW, UNIT, Tx, definition

from huahai_iot_farm import alert_rule_center as center
from huahai_iot_farm import alert_weather
from huahai_iot_farm.repository import FarmError

STATION = uuid4()


class SimulationTx(Tx):
    def __init__(self, codes=("iot.telemetry.read", "iot.weather.read"), owner=True):
        super().__init__(codes, owner)

    def all(self, sql, params=()):
        if "FROM farm.alert_weather_source_versions" in sql:
            return [
                {
                    "station_id": STATION,
                    "version": 1,
                    "provider": "TENCENT_LOCATION",
                    "observed_point_ids": ["water"],
                    "station_snapshot": {},
                    "updated_at": datetime(2020, 1, 1, tzinfo=UTC),
                }
            ]
        return super().all(sql, params)

    def resource(self, kind, value):
        return {**super().resource(kind, value), "station_id": STATION}


def forecast_condition():
    return {
        "op": "compare",
        "source": "WEATHER_FORECAST",
        "metric_code": 41101,
        "statistic": "MAX",
        "comparison": "GT",
        "value": "25",
        "forecast_hours": 24,
        "window_seconds": 86400,
        "minimum_samples": 2,
        "max_gap_seconds": 3600,
        "minimum_coverage_percent": "90",
    }


def forecast_rows(*, issued=None, expires=None, value="30"):
    return [
        {
            "unit_id": UNIT,
            "metric_code": 41101,
            "value_text": value,
            "source": "WEATHER_FORECAST",
            "input_source": "WEATHER_FORECAST",
            "source_type": "WEATHER_FORECAST",
            "source_version": 1,
            "quality": "GOOD",
            "calibration_state": "NOT_APPLICABLE",
            "point_id": str(STATION),
            "channel_id": "forecast",
            "issued_at": (issued or NOW - timedelta(minutes=20)).isoformat(),
            "valid_at": (NOW + timedelta(hours=hour)).isoformat(),
            "observed_at": (NOW + timedelta(hours=hour)).isoformat(),
            "expires_at": (expires or NOW + timedelta(days=1)).isoformat(),
        }
        for hour in range(1, 25)
    ]


def simulate(monkeypatch, *, condition=None, rows=(), forecasts=(), start=NOW, end=None, **changes):
    monkeypatch.setattr(
        center,
        "live_observations",
        lambda tx, unit, first, last, *_selectors: (
            [row for row in rows if first <= center.pond_alerts.instant(row["observed_at"]) <= last],
            False,
        ),
    )
    monkeypatch.setattr(
        alert_weather, "replay_inputs", lambda *args, **kwargs: {"items": list(forecasts), "has_more": False}
    )
    tx = SimulationTx()
    report = center.create_simulation(
        tx,
        center.SimulationCreate(
            client_command_id=uuid4(),
            definition=definition(condition=condition or forecast_condition(), **changes),
            unit_ids=[UNIT],
            start_at=start,
            end_at=end or NOW + timedelta(seconds=120),
            mode="CURRENT_HYPOTHESIS",
            reason="合成试算时钟反例",
        ),
    )["report"]
    assert [table for table, _ in tx.writes] == ["alert_simulations"]
    assert report["formal_events_written"] == report["outbox_written"] == 0
    return report["units"][0]


def test_valid_prior_forecast_completes_duration_without_new_batch(monkeypatch):
    unit = simulate(monkeypatch, forecasts=forecast_rows(), sustain_seconds=60, stale_after_seconds=3600)
    assert unit["segments"] == [{"action": "OPEN", "at": (NOW + timedelta(seconds=60)).isoformat()}]
    assert unit["result"]["truth"] == "TRUE"


def actual(at, value="3"):
    return {
        "unit_id": UNIT,
        "metric_code": 41206,
        "value_text": value,
        "observed_at": at.isoformat(),
        "quality": "GOOD",
        "calibration_state": "VERIFIED",
        "source_type": "DEVICE",
        "source": "WATER",
        "point_id": "water",
        "channel_id": "oxygen",
    }


def shifted_forecasts(start):
    offset = start - NOW
    return [
        {
            **row,
            **{
                key: (center.pond_alerts.instant(row[key]) + offset).isoformat()
                for key in ("issued_at", "valid_at", "observed_at", "expires_at")
            },
        }
        for row in forecast_rows()
    ]


@pytest.mark.parametrize("deadline", ["expires", "maximum_age"])
def test_exclusive_forecast_deadline_cannot_complete_duration(monkeypatch, deadline):
    rows = forecast_rows(expires=NOW + timedelta(seconds=60)) if deadline == "expires" else forecast_rows()
    unit = simulate(
        monkeypatch,
        forecasts=rows,
        sustain_seconds=60,
        stale_after_seconds=1260 if deadline == "maximum_age" else 3600,
    )
    assert unit["segments"] == [] and unit["result"]["truth"] == "UNKNOWN"


def test_end_is_evaluated_with_transition_at_exact_duration(monkeypatch):
    unit = simulate(monkeypatch, forecasts=forecast_rows(), sustain_seconds=120, stale_after_seconds=3600)
    assert unit["segments"] == [{"action": "OPEN", "at": (NOW + timedelta(seconds=120)).isoformat()}]


def test_forecast_window_entry_and_recovery_have_deterministic_boundary_times(monkeypatch):
    rows = forecast_rows(value="20")
    hot = {**rows[-1], "value_text": "30", "valid_at": (NOW + timedelta(days=1, seconds=30)).isoformat()}
    entered = simulate(monkeypatch, forecasts=[*rows, hot], sustain_seconds=60, stale_after_seconds=3600)
    assert entered["segments"] == [{"action": "OPEN", "at": (NOW + timedelta(seconds=90)).isoformat()}]

    rows = [
        {
            **row,
            "valid_at": (NOW + timedelta(hours=index + 0.5)).isoformat(),
            "value_text": "30" if index == 0 else "20",
        }
        for index, row in enumerate(rows)
    ]
    recovered = simulate(
        monkeypatch,
        forecasts=rows,
        end=NOW + timedelta(seconds=2000),
        sustain_seconds=0,
        recovery_seconds=60,
        stale_after_seconds=3600,
    )
    assert recovered["segments"] == [
        {"action": "OPEN", "at": NOW.isoformat()},
        {"action": "RECOVER", "at": (NOW + timedelta(seconds=1860, microseconds=1)).isoformat()},
    ]


def test_time_window_uses_boundary_not_an_invented_sample(monkeypatch):
    unit = simulate(
        monkeypatch,
        forecasts=forecast_rows(),
        end=NOW + timedelta(seconds=180),
        sustain_seconds=30,
        stale_after_seconds=3600,
        time_window={"start": "12:01", "end": "12:02", "timezone": "UTC"},
    )
    assert unit["segments"] == [{"action": "OPEN", "at": (NOW + timedelta(seconds=90)).isoformat()}]
    assert unit["result"]["truth"] == "UNKNOWN"


def test_dst_jump_over_missing_local_start_still_schedules_the_time_window(monkeypatch):
    start = datetime(2026, 3, 8, 6, 15, tzinfo=UTC)
    unit = simulate(
        monkeypatch,
        forecasts=shifted_forecasts(start),
        start=start,
        end=start + timedelta(hours=2),
        sustain_seconds=60,
        stale_after_seconds=86400,
        time_window={"start": "02:30", "end": "03:30", "timezone": "America/New_York"},
    )
    assert unit["segments"] == [{"action": "OPEN", "at": "2026-03-08T07:01:00+00:00"}]
    assert unit["result"]["truth"] == "UNKNOWN"


def test_new_batch_after_expiration_cannot_borrow_pending_or_fake_recovery(monkeypatch):
    old = forecast_rows(expires=NOW + timedelta(seconds=45))
    new = forecast_rows(issued=NOW + timedelta(seconds=60))
    restarted = simulate(monkeypatch, forecasts=[*old, *new], sustain_seconds=60, stale_after_seconds=3600)
    assert restarted["segments"] == [{"action": "OPEN", "at": (NOW + timedelta(seconds=120)).isoformat()}]
    recovered = simulate(
        monkeypatch,
        forecasts=[*old, *[{**row, "value_text": "20"} for row in new]],
        sustain_seconds=0,
        recovery_seconds=60,
        stale_after_seconds=3600,
    )
    assert recovered["segments"] == [
        {"action": "OPEN", "at": NOW.isoformat()},
        {"action": "RECOVER", "at": (NOW + timedelta(seconds=120)).isoformat()},
    ]


def test_latest_context_before_start_is_read_but_old_actual_cannot_accumulate_duration(monkeypatch):
    condition = definition()["condition"]
    rows = [actual(NOW - timedelta(seconds=30))]
    immediate = simulate(monkeypatch, condition=condition, rows=rows, sustain_seconds=0)
    assert immediate["segments"] == [{"action": "OPEN", "at": NOW.isoformat()}]
    assert center.pond_alerts.instant(immediate["context_start_at"]) < NOW
    mixed = {"op": "all", "alignment_seconds": 60, "conditions": [condition, forecast_condition()]}
    pending = simulate(
        monkeypatch,
        condition=mixed,
        rows=rows,
        forecasts=forecast_rows(),
        sustain_seconds=60,
        stale_after_seconds=3600,
    )
    assert pending["segments"] == []
    advanced = simulate(
        monkeypatch,
        condition=mixed,
        rows=[*rows, actual(NOW + timedelta(seconds=60))],
        forecasts=forecast_rows(),
        sustain_seconds=60,
        stale_after_seconds=3600,
    )
    assert advanced["segments"] == [{"action": "OPEN", "at": (NOW + timedelta(seconds=60)).isoformat()}]


def test_rolling_window_context_expiration_can_switch_to_forecast_clock(monkeypatch):
    measured = {
        **definition()["condition"],
        "statistic": "RANGE",
        "comparison": "GT",
        "value": "1",
        "window_seconds": 600,
        "minimum_samples": 2,
        "max_gap_seconds": 600,
        "minimum_coverage_percent": "90",
    }
    unit = simulate(
        monkeypatch,
        condition={"op": "any", "conditions": [measured, forecast_condition()]},
        rows=[actual(NOW - timedelta(seconds=600), "1"), actual(NOW - timedelta(seconds=30), "3")],
        forecasts=forecast_rows(),
        sustain_seconds=60,
        stale_after_seconds=3600,
    )
    assert unit["segments"] == [
        {"action": "OPEN", "at": (NOW + timedelta(seconds=60, microseconds=1)).isoformat()}
    ]


def test_natural_day_coverage_loss_is_a_clock_boundary(monkeypatch):
    midnight = NOW.replace(hour=0)
    start = midnight + timedelta(minutes=30)
    measured = {
        **definition()["condition"],
        "statistic": "DAY_RANGE",
        "comparison": "GT",
        "value": "1",
        "timezone": "UTC",
        "minimum_samples": 2,
        "max_gap_seconds": 1800,
        "minimum_coverage_percent": "50",
    }
    unit = simulate(
        monkeypatch,
        condition={"op": "any", "conditions": [measured, forecast_condition()]},
        rows=[actual(midnight, "1"), actual(start, "3")],
        forecasts=shifted_forecasts(start),
        start=start,
        end=midnight + timedelta(minutes=63),
        sustain_seconds=60,
        stale_after_seconds=7200,
    )
    assert unit["segments"] == [
        {"action": "OPEN", "at": (midnight + timedelta(minutes=61, microseconds=1)).isoformat()}
    ]


def test_tiny_day_coverage_does_not_construct_an_out_of_range_deadline(monkeypatch):
    measured = {
        **definition()["condition"],
        "statistic": "DAY_RANGE",
        "comparison": "GT",
        "value": "1",
        "timezone": "UTC",
        "minimum_samples": 2,
        "max_gap_seconds": 86400,
        "minimum_coverage_percent": "0.000000000000000001",
    }
    unit = simulate(
        monkeypatch,
        condition=measured,
        rows=[actual(NOW.replace(hour=0), "1"), actual(NOW, "3")],
        sustain_seconds=0,
        stale_after_seconds=86400,
    )
    assert unit["segments"] == [{"action": "OPEN", "at": NOW.isoformat()}]
    assert unit["result"]["truth"] == "TRUE" and unit["evaluation_count"] == 2


def test_max_datetime_expiry_outside_window_does_not_construct_an_after_edge(monkeypatch):
    unit = simulate(
        monkeypatch,
        forecasts=forecast_rows(expires=datetime.max.replace(tzinfo=UTC)),
        sustain_seconds=60,
        stale_after_seconds=3600,
    )
    assert unit["segments"] == [{"action": "OPEN", "at": (NOW + timedelta(seconds=60)).isoformat()}]
    control = simulate(monkeypatch, forecasts=forecast_rows(), sustain_seconds=60, stale_after_seconds=3600)
    assert unit["evaluation_count"] == control["evaluation_count"]


def test_two_bounded_context_reads_deduplicate_only_identical_boundary_facts():
    calls = []
    middle = NOW - timedelta(days=7)
    shared, distinct = actual(middle), actual(middle, "8")

    def read(first, last):
        calls.append((first, last))
        return ([shared] if len(calls) == 1 else [shared, distinct]), False

    rows, truncated = center._simulation_inputs(read, NOW - timedelta(days=14), NOW)
    assert rows == [shared, distinct] and not truncated
    assert len(calls) == 2 and all(last - first == timedelta(days=7) for first, last in calls)


def test_each_source_context_cap_is_cumulative_across_both_reads():
    calls = []

    def read(first, last):
        calls.append((first, last))
        return [{"event_id": str(index), "observed_at": first.isoformat()} for index in range(1500)], False

    rows, truncated = center._simulation_inputs(read, NOW - timedelta(days=14), NOW)
    assert len(rows) == 2000 and truncated and len(calls) == 2


def test_source_lookback_is_per_condition_and_observed_reads_stay_bounded(monkeypatch):
    from huahai_iot_farm import alert_weather_observed

    water_calls, weather_calls = [], []
    water = definition()["condition"]
    observed = {
        **water,
        "source": "WEATHER_OBSERVED",
        "metric_code": 41101,
        "statistic": "MAX",
        "comparison": "GT",
        "value": "25",
        "window_seconds": 604800,
        "minimum_samples": 2,
        "max_gap_seconds": 604800,
        "minimum_coverage_percent": "90",
    }

    def read_water(tx, unit, first, last, *_selectors):
        water_calls.append((first, last))
        return [actual(NOW)], False

    def read_weather(tx, station, unit, first, last, **kwargs):
        tx.require("iot.weather.read")
        weather_calls.append((first, last))
        return {
            "items": [
                {
                    **actual(at, "30"),
                    "source": "WEATHER_OBSERVED",
                    "input_source": "WEATHER_OBSERVED",
                    "source_version": 1,
                    "metric_code": 41101,
                    "calibration_state": "NOT_APPLICABLE",
                }
                for at in (NOW - timedelta(days=7), NOW)
                if first <= at <= last
            ],
            "has_more": False,
        }

    monkeypatch.setattr(center, "live_observations", read_water)
    monkeypatch.setattr(alert_weather_observed, "observed_inputs", read_weather)
    tx = SimulationTx()
    result = center.create_simulation(
        tx,
        center.SimulationCreate(
            client_command_id=uuid4(),
            definition=definition(
                condition={"op": "all", "alignment_seconds": 60, "conditions": [water, observed]}
            ),
            unit_ids=[UNIT],
            start_at=NOW,
            end_at=NOW + timedelta(seconds=1),
            mode="CURRENT_HYPOTHESIS",
            reason="按来源有界前文",
        ),
    )
    assert water_calls == [(NOW - timedelta(seconds=120), NOW + timedelta(seconds=1))]
    assert len(weather_calls) == 2
    assert all(last - first <= timedelta(days=7) for first, last in weather_calls)
    assert result["report"]["units"][0]["sample_count"] == 3
    assert [table for table, _ in tx.writes] == ["alert_simulations"]


def test_actual_evaluation_and_segment_budgets_reject_incomplete_reports(monkeypatch):
    monkeypatch.setattr(center, "MAX_SIMULATION_EVALUATIONS", 2)
    with pytest.raises(FarmError, match="评价次数"):
        center._simulation_replay(
            definition(),
            [],
            start_at=NOW,
            end_at=NOW + timedelta(seconds=10),
            unit_id=UNIT,
            truncated=False,
            baselines={},
            unavailable_sources=set(),
            budget={"evaluations": 2, "segments": 0},
        )
    monkeypatch.setattr(center, "MAX_SIMULATION_EVALUATIONS", 20000)
    monkeypatch.setattr(center, "MAX_SIMULATION_SEGMENTS", 0)
    with pytest.raises(FarmError, match="变化时段"):
        simulate(monkeypatch, forecasts=forecast_rows(), sustain_seconds=0, stale_after_seconds=3600)


def test_incomplete_forecast_source_is_unknown_and_does_not_expand_the_clock(monkeypatch):
    original = forecast_rows()
    rows = [{**original[index % len(original)], "event_id": str(index)} for index in range(2001)]
    unit = simulate(monkeypatch, forecasts=rows, sustain_seconds=0, stale_after_seconds=3600)
    assert unit["truncated"] and unit["sample_count"] == 2000
    assert unit["result"]["truth"] == "UNKNOWN" and unit["segments"] == []
    assert unit["evaluation_count"] == 2


@pytest.mark.parametrize("codes", [(), ("iot.alert_simulations.run",)])
def test_simulation_authority_is_required_before_any_read_or_write(monkeypatch, codes):
    tx = SimulationTx(codes, owner=False)
    monkeypatch.setattr(center, "live_observations", lambda *args: pytest.fail("无权时不得读事实"))
    with pytest.raises(FarmError) as denied:
        center.create_simulation(
            tx,
            center.SimulationCreate(
                client_command_id=uuid4(),
                definition=definition(),
                unit_ids=[UNIT],
                start_at=NOW,
                end_at=NOW + timedelta(seconds=120),
                mode="CURRENT_HYPOTHESIS",
                reason="权限反例",
            ),
        )
    assert denied.value.code == "SCOPE_FORBIDDEN" and tx.writes == []


def test_forecast_simulation_does_not_gain_weather_fact_permission(monkeypatch):
    tx = SimulationTx(("iot.alert_simulations.run", "iot.telemetry.read"), owner=False)
    with pytest.raises(FarmError) as denied:
        center.create_simulation(
            tx,
            center.SimulationCreate(
                client_command_id=uuid4(),
                definition=definition(condition=forecast_condition()),
                unit_ids=[UNIT],
                start_at=NOW,
                end_at=NOW + timedelta(seconds=120),
                mode="CURRENT_HYPOTHESIS",
                reason="缺气象读取权",
            ),
        )
    assert denied.value.code == "SCOPE_FORBIDDEN" and tx.writes == []
