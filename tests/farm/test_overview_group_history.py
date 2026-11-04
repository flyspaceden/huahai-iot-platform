"""发生时管理组与当前塘授权分开；只使用内存数据。"""

import sqlite3
from decimal import Decimal
from uuid import uuid4

from test_overview import fake_tx

from huahai_iot_farm import overview as o
from huahai_iot_farm.repository import PageRows


def test_group_overview_keeps_historical_contributors_but_cards_and_access_use_current_units(monkeypatch):
    tx, a, b = fake_tx(monkeypatch, {"production.read", "photos.read"})
    units = o.visible_units(tx)
    previous, current = units[0]["group_id"], uuid4()
    units[0]["group_id"] = current
    tx.resource = lambda *_args: {}
    tx.page = lambda _sql, params, **_kwargs: PageRows(
        [u for u in o.visible_units(tx) if u["unit_id"] in params[1]], None, False
    )
    calls = []

    def production(_tx, ids, _day, group=None):
        calls.append((list(ids), group))
        return {
            str(uid): {
                "active_cycle_count": int(
                    next(u for u in units if u["unit_id"] == uid)["group_id"] == (group or current)
                ),
                "today_event_count": 2 if uid == a else 0,
                "today_feed_kg": Decimal(120 if group is None else 100 if group == previous else 20)
                if uid == a
                else None,
            }
            for uid in ids
        }

    monkeypatch.setattr(o, "_production", production)
    monkeypatch.setattr(o, "_event_count", lambda _tx, ids, _day, _group=None: int(a in ids))
    monkeypatch.setattr(
        o,
        "_photos",
        lambda _tx, ids, _day, _whole, _group=None: (
            {},
            {"state": "AVAILABLE", "today_count": int(a in ids)},
        ),
    )
    old = o.read(tx, group_id=previous)
    assert calls[-1] == ([a, b], previous), "不能先按当前组排除历史贡献塘"
    assert old["modules"]["production"]["today_feed_kg"] == 100
    assert [u["unit_id"] for u in old["units"]["items"]] == [b]
    assert old["modules"]["production"]["aggregation_basis"] == "OCCURRENCE_GROUP"
    assert o.read(tx, group_id=current)["modules"]["production"]["today_feed_kg"] == 20
    assert o.read(tx, unit_id=a)["modules"]["production"]["today_feed_kg"] == 120
    units[0]["status"] = "INACTIVE"
    monkeypatch.setattr(
        o, "visible_units", lambda _tx, include_inactive=False: units if include_inactive else [units[1]]
    )
    stopped = o.read(tx, unit_id=a)
    assert stopped["modules"]["production"]["today_feed_kg"] == 120
    assert stopped["units"]["items"] == []
    assert stopped["coverage"]["history_selected_unit_count"] == 1
    monkeypatch.setattr(o, "visible_units", lambda _tx, **_options: [units[1]])
    hidden = o.read(tx, group_id=previous)
    assert calls[-1] == ([b], previous)
    assert hidden["modules"]["production"]["today_feed_kg"] is None
    assert hidden["modules"]["production"]["today_event_count"] == 0
    assert hidden["modules"]["photos"]["today_count"] == 0


def test_group_expression_uses_proved_period_only_for_legacy_null_not_frozen_unknown():
    db = sqlite3.connect(":memory:")
    db.create_function("unit_group_at", 2, lambda _unit, when: None if when == "unknown" else when)
    db.execute(
        "CREATE TABLE facts(frozen_group_id TEXT,group_context_basis TEXT,unit_id TEXT,occurred_at TEXT)"
    )
    db.executemany(
        "INSERT INTO facts VALUES(?,?,?,?)",
        [
            ("old", "PERIOD_FROZEN", "A", "new"),
            (None, "UNPROVEN", "A", "new"),
            (None, None, "A", "old"),
            (None, None, "A", "unknown"),
        ],
    )
    expression = o._group_expression("l", "l.unit_id", "l.occurred_at").replace(
        "farm.unit_group_at", "unit_group_at"
    )
    assert [row[0] for row in db.execute("SELECT " + expression + " FROM facts l")] == [
        "old",
        None,
        "old",
        None,
    ]
    db.close()


def test_group_queries_bind_current_units_and_return_source_filters_without_losing_parameters():
    seen = []

    class Tx:
        org = uuid4()
        actor = uuid4()

        def visible_record_sql(self, _alias):
            return "b.original_author_id=%s", [self.actor]

        def membership(self):
            return {"is_reviewer": True}

        def all(self, sql, params):
            assert sql.count("%s") == len(params)
            seen.append(sql)
            return []

        def one(self, sql, params):
            assert sql.count("%s") == len(params)
            seen.append(sql)
            return {"n": 0}

    tx, unit, group = Tx(), uuid4(), uuid4()
    o._production(tx, [unit], "2026-10-17", group)
    o._event_count(tx, [unit], "2026-10-17", group)
    o._photos(tx, [unit], "2026-10-17", False, group)
    o._review(tx, {"inventory.read", "records.review"}, [unit], False, [], group)
    assert any("ra.to_unit_id=ANY" in sql and "ri.recipient_unit_id=ANY" in sql for sql in seen)
