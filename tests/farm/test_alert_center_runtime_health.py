"""规则健康合并基础与复杂执行族；不把依据不足当worker停止或安全。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from huahai_iot_farm import alert_presentation, pond_alerts, species_alerts

NOW = datetime(2026, 10, 31, 12, tzinfo=UTC)
UNIT, ORG, RULE, STATION = [uuid4() for _ in range(4)]


class Tx:
    org, actor = ORG, ORG

    def __init__(self, base=None, settings=None, complex=None):
        self.base, self.settings, self.complex = base or [], settings or [], complex or []

    def require(self, *args):
        pass

    def scope_sql(self, *args):
        return "TRUE", []

    def all(self, sql, args=()):
        if "SELECT u.unit_id,u.station_id,u.status" in sql:
            return [
                {
                    "unit_id": UNIT,
                    "station_id": STATION,
                    "status": "ACTIVE",
                    "station_status": "ACTIVE",
                    "unit_type": "POND",
                }
            ]
        if "FROM farm.pond_alert_evaluations" in sql:
            return self.base
        if "FROM farm.pond_alert_settings" in sql:
            return self.settings
        if "FROM farm.company_alert_rules r" in sql:
            return self.complex
        return []


def base(at=NOW):
    return {"unit_id": UNIT, "evaluated_at": at, "sensor_count": 1, "stale_count": 0, "rule_count": 1}


def compiled(at=NOW, truth="TRUE"):
    return {
        "unit_id": UNIT,
        "rule_id": RULE,
        "active_version": 1,
        "effective_at": NOW - timedelta(minutes=3),
        "evaluated_at": at,
        "result": {"truth": truth},
    }


@pytest.fixture
def health(monkeypatch):
    monkeypatch.setattr(
        species_alerts,
        "coverage",
        lambda *args: {"standard_incomplete_units": 0, "standard_conflict_units": 0},
    )
    return lambda tx: pond_alerts.center(tx, now=NOW)["health"]


def test_complex_rules_without_basic_rules_show_running(health):
    result = health(Tx(complex=[compiled()]))
    assert result["evaluation_state"] == "RUNNING" and result["rule_count"] == 1


def test_fresh_basic_evaluation_cannot_hide_stalled_complex_worker(health):
    result = health(
        Tx(
            base=[base()],
            settings=[{"unit_id": UNIT, "rule_count": 1, "updated_at": NOW - timedelta(minutes=5)}],
            complex=[compiled(NOW - timedelta(seconds=61))],
        )
    )
    assert result["evaluation_state"] == "STALE" and result["rule_count"] == 2


def test_current_complex_version_without_evaluation_remains_pending(health):
    result = health(
        Tx(
            base=[base()],
            settings=[{"unit_id": UNIT, "rule_count": 1, "updated_at": NOW - timedelta(minutes=5)}],
            complex=[compiled(None)],
        )
    )
    assert (
        result["evaluation_state"] == "NOT_STARTED"
        and result["pending_rule_count"] == 1
        and result["started_rule_count"] == 1
    )


def test_unknown_input_is_reported_separately_from_runtime_health(health):
    result = health(Tx(complex=[compiled(truth="UNKNOWN")]))
    assert result["evaluation_state"] == "RUNNING" and result["unknown_rule_count"] == 1


def test_stale_old_rule_state_cannot_represent_a_just_activated_version(health):
    row = compiled(NOW - timedelta(seconds=10))
    row["effective_at"] = NOW - timedelta(seconds=5)
    result = health(Tx(complex=[row]))
    assert result["evaluation_state"] == "NOT_STARTED" and result["pending_rule_count"] == 1


def test_history_only_event_uses_a_chinese_label_without_duplicating_it(monkeypatch):
    monkeypatch.setattr(
        alert_presentation, "authorized_units", lambda tx: [{"station_id": STATION, "base_name": "本地基地"}]
    )
    event = {
        "base_name": "本地基地",
        "pond_code": "34",
        "pond_name": "34号塘",
        "type_label": "自定义预警",
        "evidence": {"history_only": True},
    }
    page = alert_presentation.present(Tx(), {"items": [event]})
    assert page["items"][0]["type_label"] == "仅历史 · 自定义预警"
    assert alert_presentation.present(Tx(), page)["items"][0]["type_label"] == "仅历史 · 自定义预警"
    assert event["type_label"] == "自定义预警"
