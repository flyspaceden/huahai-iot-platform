"""日合计完整性及投喂时序；内存SQL/真实finish，不连接PG。"""

from uuid import uuid4

import pytest
from test_opening_corrections import Scene, at

from huahai_iot_farm import media, production, species_alerts, warehouse
from huahai_iot_farm.repository import Tx
from huahai_iot_farm.service import FarmService


class DailyScene(Scene):
    finish = Tx.finish

    def __init__(self):
        super().__init__()
        self.db.executescript("""
            ALTER TABLE farm.record_revisions ADD COLUMN business_date TEXT;
            CREATE VIEW farm.production_record_locations AS
              SELECT l.*,c.unit_id FROM farm.production_event_lines l
              JOIN farm.unit_cycles c ON c.cycle_id=l.cycle_id;
            CREATE TABLE farm.material_uses(revision_id TEXT,use_line_no INTEGER,organization_id TEXT,
              feeding_event_revision_id TEXT,issue_line_id TEXT,allocation_id TEXT,
              allocation_revision_id TEXT,
              source_binding_revision_id TEXT,lot_id TEXT,quantity_kg NUMERIC);
            CREATE TABLE farm.feed_record_lines(revision_id TEXT,line_no INTEGER,organization_id TEXT,
              product_id TEXT,feed_name TEXT,quantity_kg NUMERIC);
            CREATE TABLE farm.inventory_line_versions(revision_id TEXT,line_id TEXT,organization_id TEXT,
              lot_id TEXT,quantity_kg NUMERIC,from_warehouse_id TEXT,to_warehouse_id TEXT,
              recipient_group_id TEXT,recipient_unit_id TEXT,return_issue_line_id TEXT,
              return_issue_revision_id TEXT,return_allocation_id TEXT,return_allocation_revision_id TEXT);
            CREATE TABLE farm.inventory_documents(revision_id TEXT,document_type TEXT);
            CREATE TABLE farm.inventory_line_keys(line_id TEXT,record_id TEXT);
            CREATE TABLE farm.material_allocations(allocation_id TEXT,revision_id TEXT,organization_id TEXT,
              source_issue_line_id TEXT,source_binding_revision_id TEXT,to_unit_id TEXT,from_group_id TEXT,
              lot_id TEXT,quantity_kg NUMERIC);
            CREATE TABLE farm.inventory_ledger(organization_id TEXT);
        """)

    def new_revision(self, kind, when, body, **kwargs):
        record, revision = super().new_revision(kind, when, body, **kwargs)
        self.execute("UPDATE farm.record_revisions SET business_date=%s WHERE revision_id=%s",
                     (when.date().isoformat(), revision["revision_id"]))
        old = kwargs.get("old")
        return record, {**revision, "supersedes_revision_id": old["current_revision_id"] if old else None,
                        "review_requirement": "REQUIRED"}

    def issue(self, day=3, group=None, old=None):
        record, revision = self.new_revision("ISSUE", at(day), {}, old=old,
                                            record_id=old["record_id"] if old else None)
        if old:
            prior = self.one("SELECT * FROM farm.inventory_line_versions WHERE revision_id=%s",
                             (old["current_revision_id"],))
            line, lot, store = prior["line_id"], prior["lot_id"], prior["from_warehouse_id"]
        else:
            line, lot, store = uuid4(), uuid4(), uuid4()
            self.insert("inventory_line_keys", {"line_id": line, "record_id": record})
        self.insert("inventory_documents", {"revision_id": revision["revision_id"], "document_type": "ISSUE"})
        values = {"revision_id": revision["revision_id"], "line_id": line, "organization_id": self.org,
                  "lot_id": lot, "quantity_kg": 100, "from_warehouse_id": store,
                  "recipient_unit_id": None if group else self.a, "recipient_group_id": group}
        self.insert("inventory_line_versions", values)
        self.finish(record, revision)
        return values

    def use(self, issue, allocation=None):
        return {"issue_line_id": issue["line_id"], "source_binding_revision_id": issue["revision_id"],
                "lot_id": issue["lot_id"], "quantity_kg": "10",
                **({"allocation_id": allocation["allocation_id"],
                    "allocation_revision_id": allocation["revision_id"]} if allocation else {})}


@pytest.fixture
def scene(monkeypatch):
    tx = DailyScene()
    monkeypatch.setattr(species_alerts, "validate_intake_standard", lambda *_: None)
    monkeypatch.setattr(species_alerts, "sync_after_production", lambda *_: None)
    monkeypatch.setattr(production.formulas, "persist", lambda *_: {})
    monkeypatch.setattr(media, "retry_auto_archive", lambda *_: None)
    yield tx
    tx.db.close()


@pytest.mark.parametrize("second,expected", [
    ((None, "1"), (None, 5, 200, 5, False, True)),
    (("50", None), (250, None, 250, 4, True, False)),
    (("50", "1"), (250, 5, 250, 5, True, True)),
])
def test_daily_totals_separate_complete_totals_and_known_subtotals(scene, second, expected):
    tx = scene
    stock = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="1000", weight_kg="20")
    for count, weight in (("200", "4"), second):
        tx.event("TRANSFER", 2, source={"cycle_id": stock["cycle_id"], "count": count, "weight_kg": weight},
                 destinations=[{"unit_id": tx.b, "count": count, "weight_kg": weight}])
    row = object.__new__(FarmService).daily(tx, tx.b)[0]
    assert row["event_count"] == 2
    assert tuple(row[key] for key in ("count", "weight_kg", "known_count", "known_weight_kg",
                                     "count_is_complete", "weight_is_complete")) == expected


def test_daily_all_unknown_does_not_create_zero_and_correction_uses_current_rows(scene):
    tx = scene
    stock = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="1000", weight_kg="20")
    source = {"cycle_id": stock["cycle_id"], "weight_kg": "1"}
    first = tx.event("TRANSFER", 2, source=source, destinations=[{"unit_id": tx.b, "weight_kg": "1"}])
    service = object.__new__(FarmService)
    row = service.daily(tx, tx.b)[0]
    assert row["count"] is None and row["known_count"] is None and not row["count_is_complete"]
    tx.event("TRANSFER", 2, old=first, source={**source, "count": "50"},
             destinations=[{"unit_id": tx.b, "count": "50", "weight_kg": "1"}])
    row = service.daily(tx, tx.b)[0]
    assert row["count"] == row["known_count"] == 50 and row["event_count"] == 1


@pytest.mark.parametrize("feed_day,flagged", [(2, True), (3, False), (4, False)])
def test_feed_keeps_fact_but_flags_original_issue_time_and_correction_resolves(scene, feed_day, flagged):
    tx = scene
    stock = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="100")
    issue = tx.issue()
    first = tx.event("FEED", feed_day, cycle_id=stock["cycle_id"], feeds=[tx.use(issue)])
    assert first["effect_status"] == "POSTED" and first["review_status"] == "PENDING"
    assert [d["reason_code"] for d in first["discrepancies"]] == (["FEED_BEFORE_ISSUE"] if flagged else [])
    assert warehouse.summary(tx, issue["line_id"])["used_kg"] == 10
    if flagged:
        corrected = tx.event("FEED", 3, old=first, cycle_id=stock["cycle_id"], feeds=[tx.use(issue)])
        assert corrected["discrepancies"] == []
        rows = tx.all("SELECT * FROM farm.record_discrepancies")
        assert len(rows) == 1 and rows[0]["status"] == "RESOLVED"
        assert rows[0]["resolution_revision_id"] == corrected["revision_id"]
        assert len(tx.all("SELECT * FROM farm.material_uses")) == 2
        assert warehouse.summary(tx, issue["line_id"])["used_kg"] == 10
    assert tx.all("SELECT * FROM farm.inventory_ledger") == []


@pytest.mark.parametrize("feed_day,codes", [
    (2, ["FEED_BEFORE_ALLOCATION", "FEED_BEFORE_ISSUE"]),
    (3, ["FEED_BEFORE_ALLOCATION"]),
    (4, []),
])
def test_group_feed_checks_frozen_allocation_and_issue_dates_once_each(scene, feed_day, codes):
    tx = scene
    stock = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="100")
    group = uuid4()
    issue = tx.issue(group=group)
    record, revision = tx.new_revision("ALLOCATION", at(4), {})
    allocation = {"allocation_id": record, "revision_id": revision["revision_id"], "organization_id": tx.org,
                  "source_issue_line_id": issue["line_id"],
                  "source_binding_revision_id": issue["revision_id"],
                  "to_unit_id": tx.a, "from_group_id": group, "lot_id": issue["lot_id"], "quantity_kg": 50}
    tx.insert("material_allocations", allocation)
    tx.finish(record, revision)
    use = tx.use(issue, allocation)
    result = tx.event("FEED", feed_day, cycle_id=stock["cycle_id"], feeds=[use, use])
    assert result["effect_status"] == "POSTED"
    assert sorted(d["reason_code"] for d in result["discrepancies"]) == codes
    assert warehouse.summary(tx, issue["line_id"])["used_kg"] == 20


def test_issue_date_correction_never_silently_rebinds_old_feed_source(scene):
    tx = scene
    stock = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="100")
    issue = tx.issue()
    old = tx.one("SELECT * FROM farm.business_records WHERE current_revision_id=%s", (issue["revision_id"],))
    current = tx.issue(day=1, old=old)
    first = tx.event("FEED", 2, cycle_id=stock["cycle_id"], feeds=[tx.use(issue)])
    assert [d["reason_code"] for d in first["discrepancies"]] == ["FEED_BEFORE_ISSUE"]
    corrected = tx.event("FEED", 2, old=first, cycle_id=stock["cycle_id"], feeds=[tx.use(current)])
    assert corrected["discrepancies"] == []
    assert warehouse.summary(tx, issue["line_id"])["used_kg"] == 10


def test_daily_grouping_keeps_other_days_units_and_directions_separate(scene):
    tx = scene
    stock = tx.event("STOCK", 1, unit_id=tx.a, species_id=tx.species, count="1000", weight_kg="20")
    for day, target, count in ((2, tx.b, "200"), (2, tx.c, None), (3, tx.b, None)):
        tx.event("TRANSFER", day, source={"cycle_id": stock["cycle_id"], "count": count, "weight_kg": "1"},
                 destinations=[{"unit_id": target, "count": count, "weight_kg": "1"}])
    service = object.__new__(FarmService)
    rows = service.daily(tx, tx.b)
    assert [(r["business_date"], r["direction"], r["count"]) for r in rows] == [
        ("2026-10-03", "IN", None), ("2026-10-02", "IN", 200),
    ]
    source = next(r for r in service.daily(tx, tx.a) if r["business_date"] == "2026-10-02")
    assert source["direction"] == "OUT" and source["count"] is None and source["known_count"] == 200
