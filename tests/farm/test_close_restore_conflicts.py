"""撤销清塘按仍有效的重叠轮次判断；实际执行查询与单塘唯一OPEN约束。"""
import sqlite3

import pytest
from huahai_iot_farm import production


@pytest.mark.parametrize("other,expected", [
    (None, "OPEN"),
    (("VOIDED", "2026-10-12", None), "OPEN"),
    (("VOIDED", "2026-10-08", None), "OPEN"),
    (("OPEN", "2026-10-12", None), "CONFLICT"),
    (("OPEN", "2026-10-08", None), "CONFLICT"),
    (("CLOSED", "2026-09-01", "2026-09-30"), "OPEN"),
    (("CLOSED", "2026-09-25", "2026-10-02"), "CONFLICT"),
])
def test_void_close_restores_only_without_another_effective_overlapping_cycle(other, expected):
    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            ATTACH DATABASE ':memory:' AS farm;
            CREATE TABLE farm.unit_cycles(
                organization_id TEXT,unit_id TEXT,cycle_id TEXT,state TEXT,
                opened_at TEXT,closed_at TEXT,close_record_id TEXT,version INTEGER);
            CREATE UNIQUE INDEX farm.one_open_cycle ON unit_cycles(unit_id) WHERE state='OPEN';
        """)
        db.execute("INSERT INTO farm.unit_cycles VALUES('org','A','old','CLOSED','2026-10-01','2026-10-10','close-old',1)")
        if other:
            db.execute("INSERT INTO farm.unit_cycles VALUES('org','A','other',?,?,?,NULL,2)", other)
        class Tx:
            org = "org"
            def all(self, _sql, _params=()):
                return []
            def one(self, sql, params=()):
                row = db.execute(sql.replace("%s", "?").replace(" FOR UPDATE", ""), params).fetchone()
                return dict(row) if row else None
            def execute(self, sql, params=()):
                return db.execute(sql.replace("%s", "?"), params)
        tx = Tx()
        production.reverse(tx, {"record_kind": "CLOSE_CYCLE", "record_id": "close-old", "current_revision_id": "revision"}, None)
        row = db.execute("SELECT * FROM farm.unit_cycles WHERE cycle_id='old'").fetchone()
        assert row["state"] == expected
        assert row["closed_at"] is None and row["close_record_id"] is None and row["version"] == 2
        assert tx._closure_conflict == ("old" if expected == "CONFLICT" else None)
        assert db.execute("SELECT count(*) FROM farm.unit_cycles WHERE state='OPEN'").fetchone()[0] <= 1
