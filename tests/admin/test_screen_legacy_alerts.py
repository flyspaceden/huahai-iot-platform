from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest

from huahai_iot_admin import screen_legacy_alerts as legacy

ORG, BASE, UNIT = map(str, (uuid4(), uuid4(), uuid4()))
NOW = datetime.now(UTC).isoformat()


def row(**changes):
    return {
        "alert_id": str(uuid4()),
        "organization_id": ORG,
        "station_id": BASE,
        "unit_id": UNIT,
        "alert_type": "旧水质规则",
        "title": "原溶氧提醒",
        "message": "原记录，不代表当前异常",
        "metric_code": 41206,
        "severity": "HIGH",
        "original_status": "OPEN",
        "triggered_at": NOW,
        "original_acknowledged_at": None,
        "original_resolved_at": None,
        "original_suppressed_at": None,
        "source_type": "DEVICE",
        "manifest_id": str(uuid4()),
        "manifest_hash": "a" * 64,
        "cutoff_at": NOW,
        "archived_at": NOW,
        "attribution_basis": "LEGACY_CONFIRMED",
        "historical_only": True,
        "read_only": True,
        "control_eligible": False,
        "notification_eligible": False,
        "evaluation_state": "PENDING_NEW_OBSERVATION",
        **changes,
    }


class Tx:
    org = ORG

    def __init__(self, items=(), status=None):
        self.items = list(items)
        self.state = status or ("OK" if self.items else "NO_DATA")
        self.allowed = {"iot.alerts.read"}
        self.calls = []
        self.error = None

    def permissions(self):
        return self.allowed

    def one(self, sql, params):
        self.calls.append((sql, params))
        assert sql == "SELECT farm.screen_pond_legacy_alerts(%s) AS history" and params == (UNIT,)
        if self.error:
            raise self.error
        return {"history": {"items": self.items, "module_status": self.state}}


def read(tx, modules=("alerts",)):
    return legacy.read(tx, {"unit_id": UNIT, "station_id": BASE}, {"modules": modules})


@pytest.mark.parametrize("status", ["OPEN", "ACKNOWLEDGED", "RESOLVED", "SUPPRESSED"])
def test_original_status_never_becomes_live_event_or_fake_recovery(status):
    original = row(original_status=status, evidence={"private": "not public"}, handled_by="not public")
    tx = Tx([original])
    values, state = read(tx)
    assert state == "OK" and values[0]["original_status"] == status
    assert values[0]["original_resolved_at"] is None
    forbidden = {"status", "event_id", "notification_generation", "muted", "evidence", "handled_by"}
    assert not forbidden & values[0].keys()
    assert values[0]["notification_eligible"] is False and values[0]["control_eligible"] is False
    assert tx.items[0] == original


def test_explicit_dates_and_null_source_are_preserved_without_guessing():
    original = row(original_status="RESOLVED", source_type=None, original_resolved_at=NOW)
    values, _ = read(Tx([original]))
    assert values[0]["original_resolved_at"] == NOW and values[0]["source_type"] is None
    assert read(Tx())[1] == "NO_DATA"


@pytest.mark.parametrize(
    "change",
    [
        {"unit_id": str(uuid4())},
        {"organization_id": str(uuid4())},
        {"station_id": str(uuid4())},
        {"original_status": "ACTIVE"},
        {"original_status": {}},
        {"severity": "DANGER"},
        {"historical_only": False},
        {"read_only": False},
        {"control_eligible": True},
        {"notification_eligible": True},
        {"manifest_hash": "not a hash"},
        {"triggered_at": "2026-01-01"},
        {"evaluation_state": "RUNNING"},
    ],
)
def test_wrong_scope_or_historical_contract_is_not_disclosed(change):
    tx = Tx([row(**change)])
    assert read(tx) == ([], "NEEDS_REVIEW")


def test_disabled_and_forbidden_have_explicit_states_and_do_not_query():
    tx = Tx([row()])
    assert read(tx, ()) == ([], "DISABLED") and not tx.calls
    tx.allowed.clear()
    assert read(tx) == ([], "FORBIDDEN") and not tx.calls


def test_duplicate_rows_and_inconsistent_health_do_not_claim_complete_history():
    original = row()
    values, state = read(Tx([original, deepcopy(original)]))
    assert len(values) == 1 and state == "NEEDS_REVIEW"
    assert read(Tx([row()], "NO_DATA")) == ([], "UNAVAILABLE")
    assert read(Tx([], "OK")) == ([], "UNAVAILABLE")
    assert read(Tx([], "not-known")) == ([], "UNAVAILABLE")


@pytest.mark.parametrize("state", [[], {}, None, 1])
def test_malformed_module_state_is_unavailable_without_breaking_snapshot(state):
    tx = Tx()
    tx.state = state
    assert read(tx) == ([], "UNAVAILABLE")


def test_missing_migration_or_query_failure_is_unavailable_never_empty_normal():
    tx = Tx()
    tx.error = psycopg.errors.UndefinedFunction("not migrated")
    assert read(tx) == ([], "UNAVAILABLE")
