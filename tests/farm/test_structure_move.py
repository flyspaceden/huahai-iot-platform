"""换组的动作、CAS、重放与未证明历史；不访问数据库。"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.structure_move import UnitGroupMove, context, move


class Tx:
    def __init__(self):
        self.org, self.actor, self.unit_id, self.station, self.old_group, self.target = [
            uuid4() for _ in range(6)
        ]
        self.unit = {
            "unit_id": self.unit_id,
            "station_id": self.station,
            "group_id": self.old_group,
            "version": 2,
            "status": "ACTIVE",
        }
        self.group = {"group_id": self.target, "station_id": self.station, "status": "ACTIVE"}
        self.commands, self.inserted, self.locks, self.required = {}, [], [], []
        self.allowed = True

    def require(self, permission):
        self.required.append(permission)
        if not self.allowed:
            raise FarmError("SCOPE_FORBIDDEN", "未授权", 403)

    def resource(self, kind, identifier, _lock=False):
        assert identifier == (self.unit_id if kind == "unit" else self.target)
        return dict(self.unit if kind == "unit" else self.group)

    def command(self, _route, body, callback):
        if body.client_command_id not in self.commands:
            self.commands[body.client_command_id] = callback()
        return self.commands[body.client_command_id]

    def execute(self, _sql, params):
        self.locks.append(params[0])

    def insert(self, table, values):
        assert table == "unit_group_history"
        self.inserted.append(values)
        return {"history_id": uuid4(), **values}

    def one(self, sql, params):
        if "UPDATE farm.production_units" in sql:
            self.unit.update(group_id=params[0], version=self.unit["version"] + 1)
            return dict(self.unit)
        assert "farm.unit_group_at" in sql
        return {"group_id": None}


def body(tx, **changes):
    return UnitGroupMove(
        client_command_id=uuid4(), expected_version=2, group_id=tx.target, reason="调整分工", **changes
    )


def test_move_is_current_scope_cas_and_original_command_replay():
    tx = Tx()
    command = body(tx)
    first = move(tx, tx.unit_id, command)
    assert first["unit"]["group_id"] == tx.target and first["unit"]["version"] == 3
    assert first["change"]["from_group_id"] == tx.old_group
    assert tx.locks == [f"farm-production:{tx.org}", f"farm-warehouse:{tx.org}"]
    assert move(tx, tx.unit_id, command) == first and len(tx.inserted) == 1
    tx.allowed = False
    with pytest.raises(FarmError, match="未授权"):
        move(tx, tx.unit_id, command)
    assert set(tx.required) == {"structure.unit.move_group"}


@pytest.mark.parametrize("failure", ["version", "station", "same_group"])
def test_move_rejects_before_history_or_current_unit_changes(failure):
    tx = Tx()
    if failure == "version":
        tx.unit["version"] = 3
    if failure == "station":
        tx.group["station_id"] = uuid4()
    if failure == "same_group":
        tx.unit["group_id"] = tx.target
    original = dict(tx.unit)
    with pytest.raises(FarmError):
        move(tx, tx.unit_id, body(tx))
    assert tx.inserted == [] and tx.unit == original


def test_context_preserves_frozen_group_and_never_guesses_from_current_group():
    tx = Tx()
    old = context(tx, tx.unit_id, datetime.now(UTC), tx.old_group, "PERIOD_FROZEN")
    assert old == {"group_id": tx.old_group, "basis": "PERIOD_FROZEN"}
    assert context(tx, tx.unit_id, datetime(2000, 1, 1, tzinfo=UTC)) == {
        "group_id": None,
        "basis": "UNPROVEN",
    }


def test_move_keeps_inactive_archives_inactive():
    tx = Tx()
    tx.unit["status"] = tx.group["status"] = "INACTIVE"
    result = move(tx, tx.unit_id, body(tx))
    assert result["unit"]["group_id"] == tx.target
    assert result["unit"]["status"] == tx.group["status"] == "INACTIVE"
