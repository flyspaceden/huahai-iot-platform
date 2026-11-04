"""真实worker状态/事件派发：某条规则的长窗不得污染同塘独立短窗。"""

from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

from test_alert_rule_live_inputs import FORECAST, LEAF, NOW, STATION, UNIT, Tx, sample

from huahai_iot_farm import alert_rule_center as center
from huahai_iot_farm import alert_rule_worker as worker
from huahai_iot_farm import alert_weather, rule_engine


class Rules(Tx):
    def __init__(self, definitions):
        super().__init__()
        self.rules = [
            {
                "rule_id": uuid4(),
                "active_definition": rule_engine.validate_definition(
                    {**self.definition, "title": title, "condition": condition}
                ),
                "active_version": 1,
                "effective_at": NOW - timedelta(days=2),
            }
            for title, condition in definitions
        ]
        self.states, self.emitted = {}, []

    def all(self, sql, args=()):
        return self.rules if "FROM farm.company_alert_rules " in sql else []

    def one(self, sql, args=()):
        if "FROM farm.company_alert_rule_states" in sql:
            return deepcopy(self.states.get(args[1]))
        return None

    def execute(self, sql, args=()):
        if sql.startswith("INSERT INTO farm.company_alert_rule_states"):
            self.states[args[1]] = {
                "state": deepcopy(args[5].obj),
                "result": deepcopy(args[6].obj),
                "rule_version": args[3],
                "evaluated_at": args[7],
            }


def setup(monkeypatch, definitions, rows):
    tx = Rules(definitions)
    calls = []
    monkeypatch.setattr(
        center,
        "_units",
        lambda tx: [{"unit_id": UNIT, "station_id": STATION, "status": "ACTIVE", "station_status": "ACTIVE"}],
    )

    def read(tx, unit_id, start, end, metric_codes, selectors=()):
        calls.append((start, end))
        selected = [row for row in rows if start <= rule_engine.instant(row["observed_at"]) <= end]
        return selected[:2000], len(selected) > 2000

    monkeypatch.setattr(center, "live_observations", read)
    monkeypatch.setattr(
        worker,
        "_event",
        lambda tx, rule, unit, result, action, *args, **kwargs: tx.emitted.append(
            (rule["rule_id"], action, result["truth"])
        ),
    )
    return tx, calls


def test_long_day_input_limit_does_not_hide_latest_oxygen_alert(monkeypatch):
    day = {
        **LEAF,
        "statistic": "DAY_RANGE",
        "comparison": "GT",
        "value": "2",
        "minimum_samples": 2,
        "max_gap_seconds": 60,
        "minimum_coverage_percent": "1",
        "timezone": "Asia/Shanghai",
    }
    rows = [sample("6", -30 * n) for n in range(2999, 0, -1)] + [sample("2", 0)]
    original = deepcopy(rows)
    tx, calls = setup(monkeypatch, [("日变", day), ("即时低氧", LEAF)], rows)
    worker.evaluate(tx, now=NOW)
    long_rule, latest = [rule["rule_id"] for rule in tx.rules]
    assert tx.states[long_rule]["result"]["truth"] == "UNKNOWN", "长窗未完整时仍不得假装可判断"
    assert tx.states[latest]["result"]["truth"] == "TRUE"
    assert (latest, "OPEN", "TRUE") in tx.emitted
    assert NOW - timedelta(seconds=120) in [start for start, end in calls]
    assert rows == original


def test_equal_rule_windows_share_read_without_extending_other_rule_horizon(monkeypatch):
    tx, calls = setup(monkeypatch, [("低氧甲", LEAF), ("低氧乙", LEAF)], [sample("2", 0)])
    worker.evaluate(tx, now=NOW)
    assert len(calls) == 1
    assert all(state["result"]["truth"] == "TRUE" for state in tx.states.values())


def test_forecast_only_rule_does_not_query_or_inherit_truncated_water(monkeypatch):
    tx, calls = setup(monkeypatch, [("天气风险", FORECAST)], [])
    monkeypatch.setattr(alert_weather, "_source", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        alert_weather, "replay_inputs", lambda *args, **kwargs: {"items": [], "has_more": False}
    )
    worker.evaluate(tx, now=NOW)
    assert calls == []
