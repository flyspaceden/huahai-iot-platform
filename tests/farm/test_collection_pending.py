"""待核对值的独立权限、完整源范围、时间窗与安全投影；无数据库。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from huahai_iot_farm import collection_pending as pending
from huahai_iot_farm import collection_repository as repo
from huahai_iot_farm.repository import FarmError, PageRows, fail


class Tx:
    def __init__(self, values=(), permissions=("collection.read", "iot.telemetry.read")):
        self.permissions = set(permissions)
        self.pagination = (b"test-signing-key", None, "2", {"other_filter": "retained"})
        self.rows = PageRows(list(values), "signed-test-next", True)
        self.calls = []

    def require(self, code):
        self.calls.append(("require", code))
        if code not in self.permissions:
            fail("SCOPE_FORBIDDEN", "没有此功能权限", 403)

    def one(self, sql):
        self.calls.append(("sql", sql))
        assert sql == "SELECT farm.collection_attribution_revision() AS revision"
        return {"revision": 7}

    def rpc_page(self, sql, params):
        self.calls.append(("rpc", sql, params))
        return self.rows


@pytest.fixture
def scope(monkeypatch):
    calls = []
    monkeypatch.setattr(repo.identity, "member", lambda tx: None)
    monkeypatch.setattr(repo, "pending_scope", lambda tx, sensor, ids=None: calls.append((sensor, ids)))
    return calls


def reading(sensor, **changes):
    return {
        "item": {
            "event_id": str(uuid4()),
            "physical_asset_id": sensor,
            "resolution_state": "UNPROVEN",
            "collection_reason": "COLLECTION_SOURCE_TIMELINE_CONFLICT",
            "related_change_ids": [str(uuid4()), str(uuid4())],
            "metric_code": 41206,
            "value_text": "5.2",
            "unit": "mg/L",
            "quality_flags": {"quality": "SUSPECT", "calibration_state": "UNVERIFIED"},
            "wire_frame": "must-not-leave-server",
            "private_key": "must-not-leave-server",
            "unit_id": "must-not-guess-a-pond",
            **changes,
        }
    }


def window():
    end = datetime(2026, 10, 19, 10, tzinfo=UTC)
    return end - timedelta(days=7), end


@pytest.mark.parametrize("permissions", [("collection.read",), ("iot.telemetry.read",), ()])
def test_both_permissions_required_before_any_value_query(scope, permissions):
    tx = Tx(permissions=permissions)
    with pytest.raises(FarmError) as error:
        pending.read(tx, str(uuid4()), *window())
    assert error.value.status == 403
    assert not any(call[0] in {"rpc", "sql"} for call in tx.calls)


def test_safe_projection_checks_original_scopes_and_keeps_signed_pagination(scope):
    sensor = str(uuid4())
    row = reading(sensor)
    tx = Tx([row])
    result = pending.read(tx, sensor, *window())
    value = result["items"][0]
    assert value["value_text"] == "5.2" and value["quality_flags"]["quality"] == "SUSPECT"
    assert value["read_only"] is True and value["resolution_state"] == "UNPROVEN"
    assert value["quality_flags"]["control_eligible"] is False
    assert not ({"wire_frame", "private_key", "unit_id"} & value.keys())
    assert scope == [(sensor, None), (sensor, row["item"]["related_change_ids"])]
    assert result["has_more"] is True and result["next_cursor"] == "signed-test-next"
    assert tx.pagination[3]["other_filter"] == "retained"
    assert tx.pagination[3]["collection_attribution_revision"] == 7
    assert tx.pagination[3]["physical_asset_id"] == sensor
    assert tx.pagination[3]["time_from"] == result["time_from"]


def test_scope_filtered_empty_page_does_not_silently_end_pagination(scope, monkeypatch):
    sensor = str(uuid4())

    def check(tx, identifier, ids=None):
        if ids is not None:
            fail("SCOPE_FORBIDDEN", "没有原目标范围", 403)

    monkeypatch.setattr(repo, "pending_scope", check)
    result = pending.read(Tx([reading(sensor)]), sensor, *window())
    assert result["items"] == [] and result["has_more"] is True
    assert result["next_cursor"] == "signed-test-next"


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("2026-10-01T00:00:00", "2026-10-02T00:00:00Z"),
        ("2026-10-02T00:00:00Z", "2026-10-01T00:00:00Z"),
        ("2026-10-01T00:00:00Z", "2026-10-01T00:00:00Z"),
        ("2026-09-01T00:00:00Z", "2026-10-03T00:00:00Z"),
        ("1969-12-31T00:00:00Z", "1970-01-01T00:00:00Z"),
        ("2099-12-31T00:00:00Z", "2100-01-02T00:00:00Z"),
        ("0001-01-01T00:00:00+14:00", "0001-01-02T00:00:00+14:00"),
        (None, "0001-01-01T00:00:00Z"),
    ],
)
def test_bad_or_unbounded_time_range_is_rejected_before_query(scope, start, end):
    tx = Tx()
    with pytest.raises(FarmError) as error:
        pending.read(tx, str(uuid4()), start, end)
    assert error.value.status == 422
    assert not any(call[0] in {"rpc", "sql"} for call in tx.calls)


def test_default_window_is_returned_and_can_be_reused_without_cursor_binding_drift(scope):
    sensor = str(uuid4())
    tx = Tx()
    result = pending.read(tx, sensor)
    start, end = map(datetime.fromisoformat, (result["time_from"], result["time_to"]))
    assert end - start == timedelta(days=7)
    first_binding = tx.pagination[3]
    again = Tx()
    pending.read(again, sensor, result["time_from"], result["time_to"])
    assert again.pagination[3] == first_binding


@pytest.mark.parametrize(
    "changes",
    [
        {"physical_asset_id": "other-sensor"},
        {"resolution_state": "RESOLVED"},
        {"related_change_ids": []},
    ],
)
def test_incomplete_or_wrong_sensor_evidence_is_never_shown(scope, changes):
    sensor = str(uuid4())
    with pytest.raises(FarmError) as error:
        pending.read(Tx([reading(sensor, **changes)]), sensor, *window())
    assert error.value.status == 503
