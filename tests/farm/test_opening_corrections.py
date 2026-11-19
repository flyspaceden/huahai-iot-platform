"""首放改塘及首转日期的连续纯测试；SQLite不替代PG约束/事务验收。"""

import json
import re
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from psycopg.types.json import Jsonb

from huahai_iot_farm import cycle_lifecycle, media, production, species_alerts
from huahai_iot_farm.models import ProductionEvent
from huahai_iot_farm.repository import FarmError, Tx, fail, serializable


def at(day):
    return datetime(2026, 10, day, tzinfo=UTC)


class Scene:
    """执行业务查询，只有PG语法/事务外接依赖替身；不连接任何服务器。"""

    balance = Tx.balance
    discrepancy = Tx.discrepancy

    def __init__(self):
        self.org, self.actor, self.station, self.species = [uuid4() for _ in range(4)]
        self.a, self.b, self.c = [uuid4() for _ in range(3)]
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.create_function("now", 0, lambda: at(30).isoformat())
        self.db.executescript("""
            ATTACH DATABASE ':memory:' AS farm;
            ATTACH DATABASE ':memory:' AS iot;
            CREATE TABLE farm.production_units(unit_id TEXT,organization_id TEXT,station_id TEXT);
            CREATE TABLE farm.unit_cycles(cycle_id TEXT PRIMARY KEY,organization_id TEXT,station_id TEXT,
              unit_id TEXT,opened_at TEXT,closed_at TEXT,open_record_id TEXT,close_record_id TEXT,
              void_record_id TEXT,state TEXT DEFAULT 'OPEN',version INTEGER DEFAULT 1,
              date_issue_codes TEXT DEFAULT '[]',date_issue_revision_id TEXT);
            CREATE UNIQUE INDEX farm.one_open ON unit_cycles(unit_id) WHERE state='OPEN';
            CREATE TABLE farm.species(species_id TEXT,organization_id TEXT,name TEXT);
            CREATE TABLE iot.production_batches(batch_id TEXT PRIMARY KEY,station_id TEXT,batch_code TEXT,
              species TEXT,start_date TEXT,initial_quantity NUMERIC,current_quantity NUMERIC,
              farm_managed BOOLEAN,status TEXT,end_date TEXT,updated_at TEXT);
            CREATE TABLE farm.batch_profiles(batch_id TEXT PRIMARY KEY,organization_id TEXT,
              station_id TEXT,species_id TEXT,created_from_record_id TEXT,lineage_version INTEGER DEFAULT 0,
              version INTEGER DEFAULT 1,lifecycle_issue_state TEXT,last_lifecycle_event_id TEXT);
            CREATE TABLE farm.business_records(record_id TEXT PRIMARY KEY,current_revision_id TEXT,
              organization_id TEXT,record_kind TEXT,current_version INTEGER);
            CREATE TABLE farm.record_revisions(revision_id TEXT PRIMARY KEY,organization_id TEXT,
              record_id TEXT,operation TEXT,occurred_at TEXT,received_at TEXT,revision_no INTEGER);
            CREATE TABLE farm.production_events(revision_id TEXT,organization_id TEXT,station_id TEXT,
              event_type TEXT,primary_cycle_id TEXT,template_id TEXT,template_version INTEGER,
              extra_values TEXT,note TEXT,alert_standard_id TEXT,observation_unit_id TEXT,
              observation_measurement_basis TEXT);
            CREATE TABLE farm.production_event_lines(line_id TEXT,revision_id TEXT,organization_id TEXT,
              station_id TEXT,cycle_id TEXT,direction TEXT,count_value NUMERIC,weight_kg NUMERIC,
              measurement_basis TEXT);
            CREATE TABLE farm.unit_quantity_entries(entry_id TEXT,organization_id TEXT,station_id TEXT,
              cycle_id TEXT,revision_id TEXT,line_id TEXT,count_delta NUMERIC,weight_delta_kg NUMERIC,
              effect TEXT,occurred_at TEXT,reverses_entry_id TEXT UNIQUE);
            CREATE TABLE farm.batch_intakes(organization_id TEXT,station_id TEXT,batch_id TEXT,
              source_line_id TEXT,intake_kind TEXT,supplier_name TEXT,source_reference TEXT,
              arrival_at TEXT,species_id TEXT);
            CREATE TABLE farm.cycle_batch_links(organization_id TEXT,station_id TEXT,cycle_id TEXT,
              batch_id TEXT,introduced_by_revision_id TEXT,valid_from TEXT,valid_until TEXT,basis TEXT,
              interpretation_version INTEGER DEFAULT 1);
            CREATE TABLE farm.lineage_edges(organization_id TEXT,station_id TEXT,revision_id TEXT,
              from_cycle_id TEXT,to_cycle_id TEXT,source_line_id TEXT,target_line_id TEXT,occurred_at TEXT);
            CREATE TABLE farm.batch_lifecycle_events(lifecycle_event_id TEXT,organization_id TEXT,
              station_id TEXT,batch_id TEXT,action TEXT,reason_code TEXT,trigger_revision_id TEXT,
              lineage_version INTEGER,relevant_cycles TEXT,basis_hash TEXT,occurred_at TEXT);
            CREATE TABLE farm.record_discrepancies(organization_id TEXT,record_id TEXT,revision_id TEXT,
              resource_kind TEXT,resource_id TEXT,reason_code TEXT,expected_value NUMERIC,
              recorded_value NUMERIC,difference NUMERIC,status TEXT DEFAULT 'OPEN',resolved_by TEXT,
              resolution_revision_id TEXT);
            CREATE TABLE farm.cycle_start_revisions(organization_id TEXT,station_id TEXT,cycle_id TEXT,
              trigger_revision_id TEXT,previous_opened_at TEXT,opened_at TEXT,
              UNIQUE(cycle_id,trigger_revision_id));
            CREATE TABLE farm.cycle_lifecycle_events(event_id TEXT,organization_id TEXT,station_id TEXT,
              cycle_id TEXT,trigger_revision_id TEXT,action TEXT,from_state TEXT,to_state TEXT,
              version_before INTEGER,version_after INTEGER,reason_code TEXT,before_context TEXT,
              after_context TEXT,actor_id TEXT,occurred_at TEXT);
            CREATE TABLE farm.pond_species_alerts(organization_id TEXT,unit_id TEXT,version INTEGER,
              cycle_id TEXT);
        """)
        self.insert("species", {"species_id": self.species, "organization_id": self.org, "name": "测试鱼"})
        for unit in (self.a, self.b, self.c):
            self.insert("production_units", {
                "unit_id": unit, "organization_id": self.org, "station_id": self.station,
            })

    def execute(self, sql, params=()):
        if "pg_advisory_xact_lock" in sql:
            return None
        sql = re.sub(r" FOR UPDATE(?: OF [\w,]+)?", "", sql)
        sql = re.sub(r"=ANY\(%s(?:::(?:uuid|text)\[\])?\)", " IN (%s)", sql)
        sql = re.sub(r"%s::(?:timestamptz|uuid\[\]|text\[\])", "%s", sql)
        parts, values = sql.split("%s"), []
        assert len(parts) == len(params) + 1, sql
        adapted = parts[0]
        for param, tail in zip(params, parts[1:], strict=True):
            if isinstance(param, list) and " IN (" in adapted[-6:]:
                adapted += ",".join("?" for _ in param) or "NULL"
                values.extend(str(value) for value in param)
            else:
                adapted += "?"
                if isinstance(param, Jsonb):
                    param = json.dumps(serializable(param.obj))
                elif isinstance(param, list):
                    param = json.dumps(param)
                elif isinstance(param, (UUID, Decimal)):
                    param = str(param)
                elif isinstance(param, datetime):
                    param = param.isoformat()
                values.append(param)
            adapted += tail
        return self.db.execute(adapted, values)

    def all(self, sql, params=()):
        rows = []
        for raw in self.execute(sql, params).fetchall():
            row = dict(raw)
            for key, value in row.items():
                if value is None:
                    continue
                if key.endswith("_id"):
                    row[key] = UUID(value)
                elif key.endswith("_at") or key in {"valid_from", "valid_until"}:
                    row[key] = datetime.fromisoformat(value)
                elif key in {"date_issue_codes", "before_context", "after_context"}:
                    row[key] = json.loads(value)
                elif key in {"count_delta", "weight_delta_kg", "count_value", "weight_kg", "count"}:
                    row[key] = Decimal(str(value))
            rows.append(row)
        return rows

    def one(self, sql, params=()):
        rows = self.all(sql, params)
        return rows[0] if rows else None

    def insert(self, table, values):
        identity = {"unit_cycles": "cycle_id", "production_event_lines": "line_id",
                    "unit_quantity_entries": "entry_id", "cycle_lifecycle_events": "event_id",
                    "batch_lifecycle_events": "lifecycle_event_id"}.get(table)
        values = dict(values)
        if identity:
            values.setdefault(identity, uuid4())
        self.execute(f"INSERT INTO farm.{table}({','.join(values)}) VALUES({','.join(['%s'] * len(values))})",
                     tuple(values.values()))
        if table == "unit_cycles":
            return self.cycle(values["cycle_id"])
        return values

    def require(self, _permission):
        pass

    def resource(self, kind, identity, lock=False):
        assert kind == "unit"
        row = self.one("SELECT * FROM farm.production_units WHERE organization_id=%s AND unit_id=%s",
                       (self.org, identity))
        if not row:
            fail()
        return row

    def cycle(self, identity, lock=False):
        row = self.one("SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND cycle_id=%s",
                       (self.org, identity))
        if not row:
            fail()
        self.resource("unit", row["unit_id"])
        return row

    def station_day(self, _station, when):
        return when.date().isoformat()

    def new_revision(self, kind, when, _body, *, record_id=None, old=None, operation="CREATE",
                     reason=None, station_id=None):
        record_id = record_id or uuid4()
        if old is None:
            self.insert("business_records", {
                "record_id": record_id, "organization_id": self.org, "record_kind": kind,
            })
        revision = self.insert("record_revisions", {
            "revision_id": uuid4(), "organization_id": self.org, "record_id": record_id,
            "operation": operation, "occurred_at": when, "received_at": at(30),
            "revision_no": old["current_version"] + 1 if old else 1,
        })
        return record_id, {**revision, "business_date": self.station_day(station_id, when)}

    def finish(self, record_id, revision):
        self.execute("UPDATE farm.business_records SET current_revision_id=%s,current_version=%s "
                     "WHERE record_id=%s", (revision["revision_id"], revision["revision_no"], record_id))
        return {"record_id": record_id, "revision_id": revision["revision_id"],
                "revision": revision["revision_no"]}

    def event(self, kind, day, old=None, **values):
        body = ProductionEvent(client_command_id=uuid4(), event_type=kind, occurred_at=at(day), **values)
        before = self.one("SELECT * FROM farm.business_records WHERE record_id=%s", (old["record_id"],)) \
            if old else None
        self.db.execute("SAVEPOINT event")
        try:
            result = production.post(self, body, old=before, reason="现场更正" if old else None)
        except Exception:
            self.db.execute("ROLLBACK TO event")
            self.db.execute("RELEASE event")
            raise
        self.db.execute("RELEASE event")
        return result


@pytest.fixture
def scene(monkeypatch):
    tx = Scene()
    monkeypatch.setattr(species_alerts, "validate_intake_standard", lambda *_: None)
    monkeypatch.setattr(species_alerts, "sync_after_production", lambda *_: None)
    monkeypatch.setattr(production.formulas, "persist", lambda *_: {})
    monkeypatch.setattr(media, "retry_auto_archive", lambda *_: None)
    yield tx
    tx.db.close()


@pytest.mark.parametrize("keep_old_cycle", [False, True])
def test_stock_moves_a_b_a_keep_record_batch_and_original_round(scene, keep_old_cycle):
    tx = scene
    first = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="100")
    changed = tx.event("STOCK", 1, old=first, unit_id=tx.b, species_id=tx.species, count="100",
                       **({"cycle_id": first["cycle_id"]} if keep_old_cycle else {}))
    assert changed["record_id"] == first["record_id"] and changed["batch_id"] == first["batch_id"]
    assert tx.cycle(first["cycle_id"])["state"] == "VOIDED"
    back = tx.event("STOCK", 1, old=changed, unit_id=tx.a, species_id=tx.species, count="100",
                    cycle_id=changed["cycle_id"])
    assert back["cycle_id"] == first["cycle_id"] and back["revision"] == 3
    assert tx.cycle(first["cycle_id"])["state"] == "OPEN"
    assert tx.cycle(changed["cycle_id"])["state"] == "VOIDED"
    assert tx.balance(first["cycle_id"])["count"] == 100
    assert tx.balance(changed["cycle_id"])["count"] == 0
    assert len(tx.all("SELECT * FROM farm.batch_profiles")) == 1
    assert len(tx.all("SELECT * FROM farm.record_revisions")) == 3
    assert len(tx.all("SELECT * FROM farm.cycle_lifecycle_events")) == 3


@pytest.mark.parametrize("day", [2, 4])
def test_first_transfer_corrects_b_and_c_opening_and_keeps_quantities(scene, day):
    tx = scene
    stock = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="100")
    source = {"cycle_id": stock["cycle_id"], "count": "30"}
    first = tx.event("TRANSFER", 3, source=source,
                     destinations=[{"unit_id": tx.b, "count": "20"}, {"unit_id": tx.c, "count": "10"}])
    cycles = [tx.one("SELECT * FROM farm.unit_cycles WHERE unit_id=%s", (u,)) for u in (tx.b, tx.c)]
    tx.event("TRANSFER", day, old=first, source=source, destinations=[
        {"cycle_id": cycle["cycle_id"], "count": str(amount)}
        for cycle, amount in zip(cycles, (20, 10), strict=True)
    ])
    for cycle, amount in zip(cycles, (20, 10), strict=True):
        assert tx.cycle(cycle["cycle_id"])["opened_at"] == at(day)
        assert tx.balance(cycle["cycle_id"])["count"] == amount
    assert tx.balance(stock["cycle_id"])["count"] == 70
    assert len(tx.all("SELECT * FROM farm.cycle_start_revisions")) == 2


def test_stock_move_with_only_photo_preserves_photo_and_protection_restore_pointer(scene, monkeypatch):
    tx = scene
    first = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, weight_kg="20")
    tx.db.execute("CREATE TABLE farm.photos(photo_id TEXT,cycle_id TEXT,caption TEXT)")
    tx.db.execute("INSERT INTO farm.photos VALUES(?,?,?)", ("photo", str(first["cycle_id"]), "原拍摄信息"))
    tx.insert("pond_species_alerts", {
        "organization_id": tx.org, "unit_id": tx.a, "cycle_id": first["cycle_id"], "version": 2,
    })
    snapshots, exclusions = [], []
    monkeypatch.setattr(species_alerts, "sync_after_production", lambda tx, _r: snapshots.append(
        serializable(getattr(tx, "_restored_transfer_cycles", {})),
    ))
    monkeypatch.setattr(media, "retry_auto_archive", lambda _tx, excluded: exclusions.append(set(excluded)))
    moved = tx.event("STOCK", 1, old=first, unit_id=tx.b, species_id=tx.species, weight_kg="20")
    back = tx.event("STOCK", 1, old=moved, unit_id=tx.a, species_id=tx.species, weight_kg="20")
    assert tx.db.execute("SELECT * FROM farm.photos").fetchall()[0][:] == (
        "photo", str(first["cycle_id"]), "原拍摄信息",
    )
    evidence = snapshots[-1][str(first["cycle_id"])]
    assert evidence["before_context"]["species_protection"] == {
        "version": 2, "cycle_id": str(first["cycle_id"]),
    }
    assert evidence["reason_code"] == "INITIAL_STOCK_SOURCE_REMOVED"
    assert {first["cycle_id"], moved["cycle_id"]} <= exclusions[-1]
    assert back["cycle_id"] == first["cycle_id"]
    assert tx.balance(first["cycle_id"])["count"] is None
    assert tx.balance(first["cycle_id"])["weight_kg"] == 20


def test_stock_move_keeps_later_observation_and_marks_it_instead_of_voiding(scene):
    tx = scene
    first = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="100")
    observation = tx.event("OBSERVATION", 2, cycle_id=first["cycle_id"], note="原现场事实")
    moved = tx.event("STOCK", 1, old=first, unit_id=tx.b, species_id=tx.species, count="100")
    assert tx.cycle(first["cycle_id"])["state"] == "OPEN"
    assert any(d["reason_code"] == "INITIAL_STOCK_SOURCE_REMOVED_WITH_FACTS" for d in moved["discrepancies"])
    back = tx.event("STOCK", 1, old=moved, unit_id=tx.a, species_id=tx.species, count="100")
    assert back["cycle_id"] == first["cycle_id"]
    assert tx.one("SELECT * FROM farm.production_events WHERE revision_id=%s",
                  (observation["revision_id"],))["note"] == "原现场事实"


def test_stock_restore_with_new_round_preserves_both_and_marks_conflict(scene):
    tx = scene
    first = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="100")
    moved = tx.event("STOCK", 1, old=first, unit_id=tx.b, species_id=tx.species, count="100")
    newer = tx.event("STOCK", 3, unit_id=tx.a, species_id=tx.species, count="50")
    restored = tx.event("STOCK", 1, old=moved, unit_id=tx.a, species_id=tx.species, count="100")
    assert restored["cycle_id"] == first["cycle_id"]
    assert tx.cycle(first["cycle_id"])["state"] == "CONFLICT"
    assert tx.cycle(newer["cycle_id"])["state"] == "OPEN"
    conflicts = {d["resource_id"] for d in restored["discrepancies"]
                 if d["reason_code"] == "INITIAL_STOCK_RESTORE_NEW_CYCLE_CONFLICT"}
    assert conflicts == {first["cycle_id"], newer["cycle_id"]}
    assert tx.balance(first["cycle_id"])["count"] == 100
    assert tx.balance(newer["cycle_id"])["count"] == 50


@pytest.mark.parametrize("by_cycle,foreign_company", [(False, False), (True, False), (False, True)])
def test_stock_correction_cannot_cross_base_or_company_and_memory_transaction_rolls_back(
    scene, by_cycle, foreign_company,
):
    tx = scene
    first = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="100")
    other = tx.event("STOCK", 1, unit_id=tx.b, species_id=tx.species, count="20")
    foreign = uuid4()
    column = "organization_id" if foreign_company else "station_id"
    tx.execute(f"UPDATE farm.production_units SET {column}=%s WHERE unit_id=%s", (foreign, tx.b))
    tx.execute(f"UPDATE farm.unit_cycles SET {column}=%s WHERE unit_id=%s", (foreign, tx.b))
    before = list(tx.db.iterdump())
    with pytest.raises(FarmError) as error:
        tx.event("STOCK", 1, old=first, species_id=tx.species, count="100",
                 **({"cycle_id": other["cycle_id"]} if by_cycle else {"unit_id": tx.b}))
    expected = "RESOURCE_NOT_FOUND" if foreign_company else "CROSS_STATION_TRANSFER_NOT_SUPPORTED"
    assert error.value.code == expected
    assert list(tx.db.iterdump()) == before


def test_moving_second_stock_does_not_void_round_opened_by_other_record(scene):
    tx = scene
    first = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="100")
    # 2026-11-17 规则：塘内已有未结束轮次时，新放苗须明确选择加入本轮。
    second = tx.event("STOCK", 2, unit_id=tx.a, species_id=tx.species, count="20", join_open_cycle=True)
    moved = tx.event("STOCK", 2, old=second, unit_id=tx.b, species_id=tx.species, count="20")
    assert tx.cycle(first["cycle_id"])["state"] == "OPEN"
    assert tx.balance(first["cycle_id"])["count"] == 100
    back = tx.event("STOCK", 2, old=moved, unit_id=tx.a, species_id=tx.species, count="20")
    assert back["cycle_id"] == first["cycle_id"]
    assert tx.cycle(first["cycle_id"])["opened_at"] == at(1)
    assert tx.balance(first["cycle_id"])["count"] == 120


def test_implicit_first_transfer_date_preserves_following_facts_and_marks_date_issue(scene):
    tx = scene
    stock = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="100")
    source = {"cycle_id": stock["cycle_id"], "count": "20"}
    destinations = [{"unit_id": tx.b, "count": "20"}]
    first = tx.event("TRANSFER", 2, source=source, destinations=destinations)
    target = tx.one("SELECT * FROM farm.unit_cycles WHERE unit_id=%s", (tx.b,))
    observation = tx.event("OBSERVATION", 3, cycle_id=target["cycle_id"], note="不丢原观察")
    tx.event("TRANSFER", 4, old=first, source=source, destinations=destinations)
    after = tx.cycle(target["cycle_id"])
    assert after["opened_at"] == at(4)
    assert after["date_issue_codes"] == ["EVENT_BEFORE_CYCLE_START"]
    assert tx.one("SELECT * FROM farm.production_events WHERE revision_id=%s",
                  (observation["revision_id"],))["note"] == "不丢原观察"


def test_correcting_later_transfer_cannot_move_other_records_cycle_start(scene):
    tx = scene
    stock = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="100")
    target = tx.event("STOCK", 3, unit_id=tx.b, species_id=tx.species, count="50")
    source = {"cycle_id": stock["cycle_id"], "count": "20"}
    destinations = [{"cycle_id": target["cycle_id"], "count": "20"}]
    transfer = tx.event("TRANSFER", 4, source=source, destinations=destinations)
    with pytest.raises(FarmError, match="作业早于本轮开始"):
        tx.event("TRANSFER", 2, old=transfer, source=source, destinations=destinations)
    assert tx.cycle(target["cycle_id"])["opened_at"] == at(3)
    assert tx.balance(target["cycle_id"])["count"] == 70


def test_transfer_restore_uses_corrected_date_for_overlap_not_old_opening(scene):
    tx = scene
    stock = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="100")
    source = {"cycle_id": stock["cycle_id"], "count": "20"}
    first = tx.event("TRANSFER", 5, source=source, destinations=[{"unit_id": tx.b, "count": "20"}])
    original = tx.one("SELECT * FROM farm.unit_cycles WHERE unit_id=%s", (tx.b,))
    moved = tx.event("TRANSFER", 5, old=first, source=source,
                     destinations=[{"unit_id": tx.c, "count": "20"}])
    newer = tx.event("STOCK", 2, unit_id=tx.b, species_id=tx.species, count="50")
    tx.event("CLOSE_CYCLE", 3, cycle_id=newer["cycle_id"])
    result = tx.event("TRANSFER", 2, old=moved, source=source,
                      destinations=[{"unit_id": tx.b, "count": "20"}])
    assert tx.cycle(original["cycle_id"])["opened_at"] == at(2)
    assert tx.cycle(original["cycle_id"])["state"] == "CONFLICT"
    assert tx.cycle(newer["cycle_id"])["state"] == "CLOSED"
    assert any(d["reason_code"] == "INITIAL_TRANSFER_RESTORE_NEW_CYCLE_CONFLICT"
               for d in result["discrepancies"])


def test_voided_origin_without_lifecycle_proof_is_never_restored(scene):
    tx = scene
    first = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="100")
    tx.execute("UPDATE farm.unit_cycles SET state='VOIDED',void_record_id=%s WHERE cycle_id=%s",
               (first["record_id"], first["cycle_id"]))
    revision = {"record_id": first["record_id"], "revision_id": uuid4()}
    assert cycle_lifecycle.restore_opening_cycle(
        tx, first["cycle_id"], tx.a, at(1), first["record_id"], revision, kind="STOCK",
    ) is None
    with pytest.raises(FarmError, match="作废依据尚未确认"):
        cycle_lifecycle.restore_opening_cycle(
            tx, None, tx.a, at(1), first["record_id"], revision, kind="STOCK",
        )


def test_original_single_revision_unique_constraint_requires_migration_for_multi_target_date(scene):
    tx = scene
    tx.db.execute("CREATE UNIQUE INDEX farm.old_revision_key ON cycle_start_revisions(trigger_revision_id)")
    stock = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="100")
    source = {"cycle_id": stock["cycle_id"], "count": "30"}
    destinations = [{"unit_id": tx.b, "count": "20"}, {"unit_id": tx.c, "count": "10"}]
    first = tx.event("TRANSFER", 3, source=source, destinations=destinations)
    with pytest.raises(sqlite3.IntegrityError, match="trigger_revision_id"):
        tx.event("TRANSFER", 2, old=first, source=source, destinations=destinations)
    assert tx.all("SELECT * FROM farm.cycle_start_revisions") == []
    tx.db.execute("DROP INDEX farm.old_revision_key")
    tx.event("TRANSFER", 2, old=first, source=source, destinations=destinations)
    assert len(tx.all("SELECT * FROM farm.cycle_start_revisions")) == 2


@pytest.mark.parametrize("day,issues", [
    (1, []),
    (6, ["CYCLE_START_AFTER_END", "EVENT_AFTER_CYCLE_END", "EVENT_BEFORE_CYCLE_START"]),
])
def test_first_transfer_date_correction_keeps_closed_round_and_later_new_round(scene, day, issues):
    tx = scene
    stock = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="100")
    source = {"cycle_id": stock["cycle_id"], "count": "20"}
    first = tx.event("TRANSFER", 2, source=source, destinations=[{"unit_id": tx.b, "count": "20"}])
    original = tx.one("SELECT * FROM farm.unit_cycles WHERE unit_id=%s", (tx.b,))
    tx.event("CLOSE_CYCLE", 4, cycle_id=original["cycle_id"])
    newer = tx.event("STOCK", 5, unit_id=tx.b, species_id=tx.species, count="50")
    tx.event("TRANSFER", day, old=first, source=source,
             destinations=[{"cycle_id": original["cycle_id"], "count": "20"}])
    after = tx.cycle(original["cycle_id"])
    assert after["state"] == "CLOSED" and after["closed_at"] == at(4)
    assert after["opened_at"] == at(day) and after["date_issue_codes"] == issues
    assert tx.cycle(newer["cycle_id"])["state"] == "OPEN"

