"""首放更正的批次摘要与当前事实一致；本测试不连接数据库或重排塘期。"""

import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from huahai_iot_farm import media, production
from huahai_iot_farm.models import ProductionEvent


@pytest.mark.parametrize("count,weight", [("90", None), (None, "12.5")])
def test_accepted_stock_correction_updates_batch_summary_without_rewriting_original_revision(
    monkeypatch, count, weight
):
    organization, station, unit, cycle_id, batch_id, record_id = [uuid4() for _ in range(6)]
    species_id, old_revision, revision_id = [uuid4() for _ in range(3)]
    opened = datetime(2026, 10, 15, 8, tzinfo=UTC)
    occurred = datetime(2026, 10, 16, 18, tzinfo=UTC)
    cycle = {"cycle_id": cycle_id, "unit_id": unit, "station_id": station, "opened_at": opened}
    inserted = []
    db = sqlite3.connect(":memory:")
    db.execute("ATTACH DATABASE ':memory:' AS iot")
    db.execute(
        "CREATE TABLE iot.production_batches(batch_id TEXT PRIMARY KEY, start_date TEXT, "
        "initial_quantity TEXT, updated_at TEXT)"
    )
    db.execute("INSERT INTO iot.production_batches VALUES(?,?,?,NULL)", (str(batch_id), "2026-10-15", "100"))

    class Tx:
        org = organization
        finished = False

        def require(self, _permission):
            pass

        def execute(self, sql, params=()):
            if "UPDATE iot.production_batches" in sql:
                assert self.finished, "摘要必须在新首放版本正式切换后更新"
                values = tuple(str(value) if value is not None else None for value in params)
                db.execute(sql.replace("%s", "?").replace("now()", "CURRENT_TIMESTAMP"), values)

        def one(self, sql, _params=()):
            if "SELECT primary_cycle_id" in sql:
                return {"primary_cycle_id": cycle_id}
            if "FROM farm.species" in sql:
                return {"species_id": species_id, "name": "测试鱼种"}
            if "created_from_record_id" in sql:
                return {"batch_id": batch_id, "station_id": station, "species_id": species_id}
            raise AssertionError(sql)

        def all(self, _sql, _params=()):
            return []

        def cycle(self, *_args):
            return cycle

        def resource(self, kind, identity, lock=False):
            assert kind == "unit" and identity == unit
            return {"station_id": station, "unit_id": unit}

        def station_day(self, _station, when):
            return when.astimezone(ZoneInfo("Asia/Shanghai")).date()

        def new_revision(self, *_args, **_kwargs):
            return record_id, {
                "revision_id": revision_id,
                "record_id": record_id,
                "business_date": self.station_day(station, occurred),
            }

        def insert(self, table, values):
            inserted.append((table, values))
            return {"line_id": uuid4(), **values}

        def balance(self, _cycle):
            return {
                "count": Decimal(count) if count else None,
                "weight_kg": Decimal(weight) if weight else None,
            }

        def finish(self, *_args):
            self.finished = True
            return {"revision": 2}

    monkeypatch.setattr(production, "validate_template", lambda *_args: None)
    monkeypatch.setattr(production, "cycle_for", lambda *_args, **_kwargs: cycle)
    monkeypatch.setattr(production, "reverse", lambda *_args: None)
    monkeypatch.setattr(production, "change_cycle_start", lambda *_args: None)
    monkeypatch.setattr(production, "reconcile_cycle_dates", lambda *_args: None)
    monkeypatch.setattr(production, "rebuild_lineage", lambda *_args: set())
    monkeypatch.setattr(production, "recompute", lambda *_args: None)
    monkeypatch.setattr(production.formulas, "persist", lambda *_args: {})
    monkeypatch.setattr(media, "retry_auto_archive", lambda *_args: None)
    body = ProductionEvent(
        client_command_id=uuid4(),
        event_type="STOCK",
        unit_id=unit,
        cycle_id=cycle_id,
        species_id=species_id,
        batch_id=batch_id,
        count=count,
        weight_kg=weight,
        occurred_at=occurred,
    )
    original = {"record_id": record_id, "record_kind": "STOCK", "current_revision_id": old_revision}
    try:
        response = production.post(Tx(), body, old=original, reason="首放日期和数量核对更正")
        saved = db.execute("SELECT start_date,initial_quantity FROM iot.production_batches").fetchone()
        assert saved == ("2026-10-17", count)
        assert response["batch_id"] == batch_id
        intake = next(values for table, values in inserted if table == "batch_intakes")
        assert intake["arrival_at"] == occurred and intake["batch_id"] == batch_id
        assert cycle["opened_at"] == opened
        assert original["current_revision_id"] == old_revision
    finally:
        db.close()
