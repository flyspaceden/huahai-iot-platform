"""实际公司规则评价器＋显式内存事实；不连接数据库、通知服务或现场设备。"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from huahai_iot_farm import alert_rule_center as center
from huahai_iot_farm import alert_rule_worker as worker
from huahai_iot_farm import alert_weather, alert_weather_observed, rule_engine

NOW = datetime(2026, 10, 31, 12, tzinfo=UTC)
UNIT, ORG, RULE, STATION = [uuid4() for _ in range(4)]
LEAF = {
    "op": "compare",
    "source": "WATER",
    "metric_code": 41206,
    "statistic": "LATEST",
    "comparison": "LT",
    "value": "4",
}
FORECAST = {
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


def sample(value, seconds, metric=41206, received=None):
    return {
        "event_id": str(uuid4()),
        "unit_id": str(UNIT),
        "metric_code": metric,
        "value_text": str(value),
        "observed_at": (NOW + timedelta(seconds=seconds)).isoformat(),
        "received_at": (NOW + timedelta(seconds=seconds if received is None else received)).isoformat(),
        "source_type": "DEVICE",
        "quality": "GOOD",
        "calibration_state": "VERIFIED",
        "point_id": "point",
        "gateway_id": "box",
        "channel_id": str(metric),
        "current_source": True,
    }


class Tx:
    org, actor = ORG, ORG

    def __init__(self, sustain=0, condition=None, effective=0):
        self.definition = rule_engine.validate_definition(
            {
                "title": "本地测试规则",
                "condition": condition or LEAF,
                "severity": "CRITICAL",
                "sustain_seconds": sustain,
                "recovery_seconds": 0,
                "stale_after_seconds": 120,
                "unit_ids": [str(UNIT)],
            }
        )
        self.effective = NOW + timedelta(seconds=effective)
        self.state, self.events, self.active, self.notifications, self.history = None, [], False, [], set()

    def require(self, permission):
        pass

    def permissions(self):
        return {"iot.alerts.read", "iot.telemetry.read"}

    def is_company_permission_owner(self):
        return True

    def all(self, sql, args=()):
        return (
            [
                {
                    "rule_id": RULE,
                    "active_definition": self.definition,
                    "active_version": 1,
                    "effective_at": self.effective,
                }
            ]
            if "FROM farm.company_alert_rules " in sql
            else []
        )

    def one(self, sql, args=()):
        if "SELECT evidence,observed_at,triggered_at FROM farm.pond_alert_events" in sql and self.active:
            return {
                "evidence": {"condition_result": {"clock_at": self.notifications[-1]}},
                "observed_at": self.notifications[-1],
                "triggered_at": self.notifications[-1],
            }
        return deepcopy(self.state) if "FROM farm.company_alert_rule_states" in sql else None

    def execute(self, sql, args=()):
        if sql.startswith("INSERT INTO farm.company_alert_rule_states"):
            self.state = {
                "state": deepcopy(args[5].obj),
                "result": deepcopy(args[6].obj),
                "rule_version": args[3],
                "evaluated_at": args[7],
            }


@pytest.fixture
def evaluate(monkeypatch):
    monkeypatch.setattr(
        center,
        "_units",
        lambda tx: [{"unit_id": UNIT, "station_id": STATION, "status": "ACTIVE", "station_status": "ACTIVE"}],
    )

    def event(tx, rule, unit, result, action, now, definition, policy, **kwargs):
        if kwargs.get("history"):
            tx.events.append((action, result["observed_at"]))
            if kwargs["history"].get("notify"):
                if action == "OPEN":
                    tx.notifications.append(result["observed_at"])
            else:
                tx.history.add(kwargs["history"]["episode_key"])
            return
        if action == "OPEN" and not tx.active or action == "RECOVER" and tx.active:
            tx.events.append((action, result["observed_at"]))
            if action == "OPEN":
                tx.notifications.append(result["observed_at"])
        tx.active = action == "OPEN"

    monkeypatch.setattr(worker, "_event", event)

    def run(tx, rows, seconds, truncated=False):
        monkeypatch.setattr(
            center,
            "live_observations",
            lambda tx, unit, start, end, metric_codes, selectors=(): (
                [row for row in rows if start <= rule_engine.instant(row["observed_at"]) <= end],
                truncated,
            ),
        )
        worker.evaluate(tx, now=NOW + timedelta(seconds=seconds))
        return tx.state

    return run


def actions(tx):
    return [action for action, at in tx.events]


def test_short_abnormality_then_recovery_between_scans_is_retained(evaluate):
    tx = Tx()
    rows = [sample(2, 1), sample(8, 2)]
    evaluate(tx, rows, 5)
    assert actions(tx) == ["OPEN", "RECOVER"] and tx.state["result"]["truth"] == "FALSE"
    assert len(tx.notifications) == 1 and not tx.history
    evaluate(tx, rows, 6)
    assert actions(tx) == ["OPEN", "RECOVER"]


def test_normal_sample_between_scans_breaks_sustain_time(evaluate):
    tx = Tx(sustain=30)
    rows = [sample(2, 0)]
    evaluate(tx, rows, 0)
    rows += [sample(8, 10), sample(2, 20), sample(2, 40)]
    evaluate(tx, rows, 40)
    assert not tx.events
    rows.append(sample(2, 60))
    evaluate(tx, rows, 60)
    assert actions(tx) == ["OPEN"]


def test_repeated_scan_of_same_actual_sample_cannot_advance_sustain(evaluate):
    tx = Tx(sustain=30)
    rows = [sample(2, 0)]
    for seconds in [0, 20, 40]:
        evaluate(tx, rows, seconds)
    assert not tx.events
    rows.append(sample(2, 41))
    evaluate(tx, rows, 41)
    assert actions(tx) == ["OPEN"]


def test_new_rule_starts_sustain_at_effective_time_using_fresh_prior_sample(evaluate):
    tx = Tx(sustain=30, effective=10)
    rows = [sample(2, 0)]
    evaluate(tx, rows, 12)
    assert not tx.events
    assert tx.state["state"]["bad_since"] == (NOW + timedelta(seconds=10)).isoformat()
    rows.append(sample(2, 40))
    evaluate(tx, rows, 40)
    assert actions(tx) == ["OPEN"]


def test_simultaneous_metrics_are_grouped_and_future_samples_not_used_early(evaluate):
    tx = Tx(
        condition={
            "op": "all",
            "alignment_seconds": 0,
            "conditions": [LEAF, {**LEAF, "metric_code": 41201, "comparison": "GT", "value": "9"}],
        }
    )
    evaluate(tx, [sample(2, 1), sample(8, 2), sample(10, 2, 41201)], 5)
    assert not tx.events


def test_late_normal_sample_cannot_leave_false_sustain_proof(evaluate):
    tx = Tx(sustain=30)
    rows = [sample(2, 0)]
    evaluate(tx, rows, 0)
    rows.append(sample(2, 20))
    evaluate(tx, rows, 20)
    rows += [sample(8, 10), sample(2, 40)]
    evaluate(tx, rows, 40)
    assert not tx.events


def test_two_separate_episodes_between_scans_remain_separate(evaluate):
    tx = Tx()
    evaluate(tx, [sample(2, 1), sample(8, 2), sample(2, 3), sample(8, 4)], 5)
    assert actions(tx) == ["OPEN", "RECOVER", "OPEN", "RECOVER"]


def test_truncated_source_does_not_prove_continuous_risk(evaluate):
    tx = Tx(sustain=30)
    rows = [sample(2, 0)]
    evaluate(tx, rows, 0)
    rows.append(sample(2, 40))
    evaluate(tx, rows, 40, truncated=True)
    assert tx.state["result"]["truth"] == "UNKNOWN" and not tx.events


def test_buffered_recovered_episode_is_history_only_without_phone_notification(evaluate):
    tx = Tx()
    rows = [sample(8, 0)]
    evaluate(tx, rows, 0)
    evaluate(tx, rows, 30)
    rows += [sample(2, 10, received=40), sample(8, 20, received=40)]
    evaluate(tx, rows, 40)
    assert actions(tx) == ["OPEN", "RECOVER"] and len(tx.history) == 1 and not tx.notifications
    evaluate(tx, rows, 41)
    assert actions(tx) == ["OPEN", "RECOVER"]


def test_buffered_but_still_current_risk_notifies_now(evaluate):
    tx = Tx()
    rows = [sample(8, 0)]
    evaluate(tx, rows, 0)
    evaluate(tx, rows, 30)
    rows += [sample(2, 10, received=40), sample(2, 40, received=40)]
    evaluate(tx, rows, 40)
    assert actions(tx) == ["OPEN"] and len(tx.notifications) == 1 and not tx.history


def test_buffered_closed_episode_before_latest_seen_normal_still_enters_history(evaluate):
    tx = Tx()
    rows = [sample(8, 0)]
    evaluate(tx, rows, 0)
    rows.append(sample(8, 30))
    evaluate(tx, rows, 30)
    rows += [sample(2, 10, received=40), sample(8, 20, received=40)]
    evaluate(tx, rows, 40)
    assert actions(tx) == ["OPEN", "RECOVER"] and len(tx.history) == 1 and not tx.notifications


def test_late_recovery_after_active_episode_then_current_risk_starts_a_new_reminder(evaluate):
    tx = Tx()
    rows = [sample(2, 0)]
    evaluate(tx, rows, 0)
    rows.append(sample(2, 20))
    evaluate(tx, rows, 20)
    rows += [sample(8, 10, received=40), sample(2, 40, received=40)]
    evaluate(tx, rows, 40)
    assert actions(tx) == ["OPEN", "RECOVER", "OPEN"] and len(tx.notifications) == 2


def test_late_normal_before_the_actual_trigger_does_not_repeat_the_current_reminder(evaluate):
    tx = Tx(sustain=30)
    rows = [sample(2, 0)]
    evaluate(tx, rows, 0)
    for seconds in [20, 40]:
        rows.append(sample(2, seconds))
        evaluate(tx, rows, seconds)
    rows += [sample(8, 10, received=50), sample(2, 50)]
    evaluate(tx, rows, 50)
    assert actions(tx) == ["OPEN"] and len(tx.notifications) == 1


def test_existing_active_state_without_new_live_fields_does_not_swallow_late_recovery(evaluate):
    tx = Tx()
    rows = [sample(2, 0)]
    evaluate(tx, rows, 0)
    rows.append(sample(2, 20))
    evaluate(tx, rows, 20)
    for key in list(tx.state["state"]):
        if key.startswith("live_"):
            tx.state["state"].pop(key)
    rows += [sample(8, 10, received=40), sample(2, 40, received=40)]
    evaluate(tx, rows, 40)
    assert actions(tx) == ["OPEN", "RECOVER", "OPEN"] and len(tx.notifications) == 2


def historical(row, **changes):
    return {
        **row,
        "current_source": False,
        "collection_provenance": {
            "managed": True,
            "resolution_state": "RESOLVED",
            "organization_id": str(ORG),
            "unit_id": str(UNIT),
            "effective_from": NOW.isoformat(),
            "effective_until": (NOW + timedelta(seconds=30)).isoformat(),
            **changes,
        },
    }


def test_proven_former_pond_closed_episode_is_history_only_and_current_stays_unknown(evaluate):
    tx = Tx()
    rows = [historical(sample(2, 10, received=40)), historical(sample(8, 20, received=40))]
    original = deepcopy(rows)
    evaluate(tx, rows, 40)
    assert actions(tx) == ["OPEN", "RECOVER"] and len(tx.history) == 1 and not tx.notifications
    assert (
        tx.state["result"]["truth"] == "UNKNOWN" and not tx.state["state"].get("active") and rows == original
    )


def test_former_pond_low_without_recovery_cannot_revive_a_current_alarm(evaluate):
    tx = Tx()
    rows = [historical(sample(2, 10, received=40))]
    evaluate(tx, rows, 40)
    assert (
        not tx.events
        and not tx.notifications
        and tx.state["result"]["truth"] == "UNKNOWN"
        and not tx.state["state"].get("active")
    )


def test_timely_received_closed_episode_still_notifies_when_box_moves_before_worker_scan(evaluate):
    tx = Tx()
    rows = [
        historical(sample(2, 1), effective_until=(NOW + timedelta(seconds=3)).isoformat()),
        historical(sample(8, 2), effective_until=(NOW + timedelta(seconds=3)).isoformat()),
    ]
    evaluate(tx, rows, 5)
    assert actions(tx) == ["OPEN", "RECOVER"] and len(tx.notifications) == 1 and not tx.history
    assert tx.state["result"]["truth"] == "UNKNOWN"


def test_buffered_closed_history_survives_a_later_seen_normal_and_current_source_unknown(evaluate):
    tx = Tx()
    rows = [sample(8, 0)]
    evaluate(tx, rows, 0)
    rows.append(sample(8, 30))
    evaluate(tx, rows, 30)
    rows = [historical(row, effective_until=(NOW + timedelta(seconds=35)).isoformat()) for row in rows]
    rows += [
        historical(sample(2, 10, received=40), effective_until=(NOW + timedelta(seconds=35)).isoformat()),
        historical(sample(8, 20, received=40), effective_until=(NOW + timedelta(seconds=35)).isoformat()),
    ]
    evaluate(tx, rows, 40)
    assert actions(tx) == ["OPEN", "RECOVER"] and len(tx.history) == 1 and not tx.notifications
    assert tx.state["result"]["truth"] == "UNKNOWN" and not tx.state["state"].get("active")


@pytest.mark.parametrize(
    "change",
    [
        {"resolution_state": "UNPROVEN"},
        {"organization_id": str(uuid4())},
        {"unit_id": str(uuid4())},
        {"effective_from": (NOW + timedelta(seconds=15)).isoformat()},
    ],
)
def test_historical_attribution_requires_same_company_unit_and_proven_interval(evaluate, change):
    tx = Tx()
    evaluate(tx, [historical(sample(2, 10), **change), historical(sample(8, 20), **change)], 40)
    assert not tx.events and not tx.notifications


def test_irrelevant_metrics_do_not_schedule_extra_rule_evaluations(evaluate, monkeypatch):
    tx = Tx(sustain=30)
    rows = [sample(2, 0), sample(2, 40)] + [sample(20, seconds, 41201) for seconds in range(1, 40)]
    original = center._result
    calls = []

    def measured(*args, **kwargs):
        calls.append(kwargs["now"])
        return original(*args, **kwargs)

    monkeypatch.setattr(center, "_result", measured)
    evaluate(tx, rows, 40)
    assert actions(tx) == ["OPEN"] and len(calls) <= 5


def forecast(issued=0, expires=200):
    return [
        {
            "event_id": str(issued) + ":" + str(hour),
            "unit_id": str(UNIT),
            "metric_code": 41101,
            "value_text": "30",
            "source": "WEATHER_FORECAST",
            "input_source": "WEATHER_FORECAST",
            "source_type": "WEATHER_FORECAST",
            "quality": "GOOD",
            "calibration_state": "NOT_APPLICABLE",
            "current_source": True,
            "point_id": "weather",
            "channel_id": "air",
            "issued_at": (NOW + timedelta(seconds=issued)).isoformat(),
            "valid_at": (NOW + timedelta(hours=hour)).isoformat(),
            "expires_at": (NOW + timedelta(seconds=expires)).isoformat(),
            "forecast_batch_id": str(issued),
            "source_version": 1,
        }
        for hour in range(1, 25)
    ]


def test_valid_forecast_advances_wall_clock_without_new_batch(evaluate, monkeypatch):
    tx = Tx(sustain=30, condition=FORECAST)
    monkeypatch.setattr(
        alert_weather, "replay_inputs", lambda *args, **kwargs: {"items": forecast(), "has_more": False}
    )
    evaluate(tx, [], 0)
    evaluate(tx, [], 40)
    assert actions(tx) == ["OPEN"] and len(tx.notifications) == 1


def test_expired_forecast_cannot_finish_sustain(evaluate, monkeypatch):
    tx = Tx(sustain=30, condition=FORECAST)
    monkeypatch.setattr(
        alert_weather,
        "replay_inputs",
        lambda *args, **kwargs: {"items": forecast(expires=10), "has_more": False},
    )
    evaluate(tx, [], 0)
    evaluate(tx, [], 40)
    assert not tx.events and tx.state["result"]["truth"] == "UNKNOWN"


def test_first_scan_of_already_expired_forecast_cannot_create_a_current_alarm(evaluate, monkeypatch):
    tx = Tx(condition=FORECAST)
    monkeypatch.setattr(
        alert_weather,
        "replay_inputs",
        lambda *args, **kwargs: {"items": forecast(expires=10), "has_more": False},
    )
    evaluate(tx, [], 20)
    assert (
        not tx.notifications
        and not tx.state["state"].get("active")
        and tx.state["result"]["truth"] == "UNKNOWN"
    )


def test_valid_forecast_batches_preserve_continuity_across_refresh(evaluate, monkeypatch):
    tx = Tx(sustain=30, condition=FORECAST)
    batches = forecast()
    monkeypatch.setattr(
        alert_weather, "replay_inputs", lambda *args, **kwargs: {"items": batches, "has_more": False}
    )
    evaluate(tx, [], 0)
    batches += forecast(issued=20, expires=220)
    evaluate(tx, [], 40)
    assert actions(tx) == ["OPEN"] and len(tx.notifications) == 1


def test_combination_with_real_water_still_requires_new_actual_sample(evaluate, monkeypatch):
    tx = Tx(sustain=30, condition={"op": "all", "alignment_seconds": 60, "conditions": [LEAF, FORECAST]})
    monkeypatch.setattr(
        alert_weather, "replay_inputs", lambda *args, **kwargs: {"items": forecast(), "has_more": False}
    )
    rows = [sample(2, 0)]
    evaluate(tx, rows, 0)
    evaluate(tx, rows, 40)
    assert not tx.events
    rows.append(sample(2, 41))
    evaluate(tx, rows, 41)
    assert actions(tx) == ["OPEN"]


@pytest.mark.parametrize("same_station", [True, False])
def test_historical_weather_remains_shared_only_within_its_proven_base(evaluate, monkeypatch, same_station):
    tx = Tx(
        condition={
            **LEAF,
            "source": "WEATHER_OBSERVED",
            "metric_code": 41101,
            "comparison": "GT",
            "value": "25",
        }
    )
    rows = [
        historical(
            sample(30, 1, 41101),
            unit_id=str(uuid4()),
            business_station_id=str(STATION if same_station else uuid4()),
            effective_until=(NOW + timedelta(seconds=3)).isoformat(),
        ),
        historical(
            sample(20, 2, 41101),
            unit_id=str(uuid4()),
            business_station_id=str(STATION if same_station else uuid4()),
            effective_until=(NOW + timedelta(seconds=3)).isoformat(),
        ),
    ]
    rows = [
        {**row, "input_source": "WEATHER_OBSERVED", "source": "WEATHER_OBSERVED", "station_id": str(STATION)}
        for row in rows
    ]
    monkeypatch.setattr(
        alert_weather_observed, "observed_inputs", lambda *args, **kwargs: {"items": rows, "has_more": False}
    )
    evaluate(tx, [], 5)
    assert actions(tx) == (["OPEN", "RECOVER"] if same_station else [])
    assert len(tx.notifications) == (1 if same_station else 0) and tx.state["result"]["truth"] == "UNKNOWN"
