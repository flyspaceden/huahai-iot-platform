"""转塘首次来源更正的轮次及照片保护；只用内存替身，不连接数据库。"""

import sqlite3
from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from huahai_iot_farm import cycle_lifecycle, media, production
from huahai_iot_farm.models import ProductionEvent, Void
from huahai_iot_farm.repository import FarmError, fail
from huahai_iot_farm.service import FarmService


class PhotoTx:
    def __init__(self):
        self.org, self.actor, self.cycle_id = (uuid4() for _ in range(3))
        self.old = {
            "assignment_id": uuid4(),
            "assignment_version": 2,
            "state": "UNIT_CYCLE",
            "method": "AUTO",
            "cycle_id": self.cycle_id,
            "unit_id": uuid4(),
            "station_id": uuid4(),
            "geometry_version_id": uuid4(),
        }
        self.queries = []
        self.cycle_state = "VOIDED"

    def one(self, query, params=()):
        self.queries.append((query, params))
        if "photo_assignment_revisions" in query:
            return self.old
        assert params == (self.org, self.cycle_id)
        return {
            "state": self.cycle_state,
            "date_issue_codes": [],
            "opened_at": datetime(2026, 10, 28, 20, tzinfo=UTC),
            "closed_at": None,
        }

    def all(self, *_args):
        raise AssertionError("轮次作废不能重试匹配照片或读取另一轮")

    def insert(self, *_args):
        raise AssertionError("派生照片提示不能写修订")

    def execute(self, *_args):
        raise AssertionError("派生照片提示不能修改归属或日期")


@pytest.mark.parametrize("capture_at", [None, datetime(2026, 10, 28, 20, 5, tzinfo=UTC)])
def test_voided_cycle_photo_only_derives_review_hint_and_preserves_all_photo_facts(capture_at):
    tx = PhotoTx()
    photo = {
        "photo_id": uuid4(),
        "cycle_id": tx.cycle_id,
        "capture_at": capture_at,
        "capture_local_date": "2026-10-29",
        "time_zone": "Asia/Shanghai",
        "current_assignment_id": tx.old["assignment_id"],
        "assignment_version": 2,
        "unit_id": tx.old["unit_id"],
        "content_history": ["原版本"],
    }
    original = deepcopy(photo)
    assert media.cycle_date_context(tx, photo) == {
        "cycle_date_state": "NEEDS_REVIEW",
        "cycle_date_issue_codes": ["CYCLE_VOIDED"],
    }
    assert photo == original
    assert media.assign(tx, photo) == tx.old
    assert photo == original


def test_transfer_lifecycle_preserves_already_assigned_photo_cycles_but_allows_unassigned_candidates():
    org, cycle = uuid4(), uuid4()

    class Tx:
        def all(self, query, params):
            assert "a.cycle_id IS NULL OR NOT(a.cycle_id=ANY(%s::uuid[]))" in query
            assert params == (org, [cycle])
            return []

    tx = Tx()
    tx.org = org
    media.retry_auto_archive(tx, {cycle})


def test_original_photo_void_hint_clears_after_same_cycle_restores_without_a_photo_write():
    tx = PhotoTx()
    picture = {"cycle_id": tx.cycle_id, "capture_at": datetime(2026, 10, 28, 20, 5, tzinfo=UTC)}
    original = deepcopy(picture)
    assert media.cycle_date_context(tx, picture)["cycle_date_issue_codes"] == ["CYCLE_VOIDED"]
    tx.cycle_state = "OPEN"
    assert media.cycle_date_context(tx, picture) == {
        "cycle_date_state": "CLEAR",
        "cycle_date_issue_codes": [],
    }
    assert picture == original


def test_current_reference_query_uses_effective_revision_and_primary_without_a_quantity_line():
    org, creator, other_record, cycle, first, corrected, observation = [str(uuid4()) for _ in range(7)]
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        ATTACH DATABASE ':memory:' AS farm;
        CREATE TABLE farm.production_events(revision_id TEXT,organization_id TEXT,
            event_type TEXT,primary_cycle_id TEXT);
        CREATE TABLE farm.record_revisions(revision_id TEXT,organization_id TEXT,
            record_id TEXT,operation TEXT);
        CREATE TABLE farm.business_records(record_id TEXT,organization_id TEXT,
            current_revision_id TEXT,record_kind TEXT);
        CREATE TABLE farm.production_event_lines(revision_id TEXT,organization_id TEXT,
            cycle_id TEXT,direction TEXT,count_value NUMERIC,weight_kg NUMERIC);
    """)
    db.execute("INSERT INTO farm.business_records VALUES(?,?,?,'TRANSFER')", (creator, org, corrected))
    db.execute(
        "INSERT INTO farm.business_records VALUES(?,?,?,'OBSERVATION')", (other_record, org, observation)
    )
    for revision, record in [(first, creator), (corrected, creator), (observation, other_record)]:
        db.execute("INSERT INTO farm.record_revisions VALUES(?,?,?,'CREATE')", (revision, org, record))
    for revision, kind, primary in [
        (first, "TRANSFER", None),
        (corrected, "TRANSFER", None),
        (observation, "OBSERVATION", cycle),
    ]:
        db.execute("INSERT INTO farm.production_events VALUES(?,?,?,?)", (revision, org, kind, primary))
    db.execute("INSERT INTO farm.production_event_lines VALUES(?,?,?,'IN',30,NULL)", (first, org, cycle))

    class Tx:
        def one(self, query, params=()):
            row = db.execute(query.replace("%s", "?"), params).fetchone()
            return dict(row) if row else None

    tx = Tx()
    tx.org = org
    try:
        assert cycle_lifecycle._known_opening_origin(
            tx, {"open_record_id": creator, "cycle_id": cycle}, creator, "TRANSFER"
        )
        assert not cycle_lifecycle._current_reference(tx, cycle, creator, own=True)
        assert cycle_lifecycle._current_reference(tx, cycle, creator, own=False)
        void_revision = str(uuid4())
        db.execute(
            "INSERT INTO farm.record_revisions VALUES(?,?,?,'VOID')", (void_revision, org, other_record)
        )
        db.execute(
            "UPDATE farm.business_records SET current_revision_id=? WHERE record_id=?",
            (void_revision, other_record),
        )
        assert not cycle_lifecycle._current_reference(tx, cycle, creator, own=False)
        assert (
            db.execute(
                "SELECT operation FROM farm.record_revisions WHERE revision_id=?", (observation,)
            ).fetchone()[0]
            == "CREATE"
        )
    finally:
        db.close()


class LifecycleTx:
    def __init__(self, *, state="OPEN", known=True, own=False, downstream=False, journal=True, newer=False):
        self.org, self.actor, self.record_id, self.cycle_id, self.unit_id, self.station_id = [
            uuid4() for _ in range(6)
        ]
        self.revision = {
            "record_id": self.record_id,
            "revision_id": uuid4(),
            "occurred_at": datetime(2026, 10, 28, 20, 5, tzinfo=UTC),
        }
        self.row = {
            "cycle_id": self.cycle_id,
            "unit_id": self.unit_id,
            "station_id": self.station_id,
            "open_record_id": self.record_id,
            "state": state,
            "opened_at": self.revision["occurred_at"],
            "closed_at": None,
            "close_record_id": None,
            "version": 4,
            "void_record_id": self.record_id if state == "VOIDED" else None,
            "date_issue_codes": [],
        }
        self.known, self.own, self.downstream, self.journal = known, own, downstream, journal
        self.other = (
            {**self.row, "cycle_id": uuid4(), "open_record_id": uuid4(), "state": "OPEN"} if newer else None
        )
        self.updates, self.events, self.discrepancies, self.queries, self.resources = [], [], [], [], []
        self.denied = False

    def resource(self, kind, identity, lock=False):
        self.resources.append((kind, identity, lock))
        assert kind == "unit" and str(identity) == str(self.unit_id)
        if self.denied:
            fail("SCOPE_FORBIDDEN", "旧目标塘授权已撤销", 403)
        return {"unit_id": self.unit_id, "station_id": self.station_id}

    def one(self, query, params=()):
        self.queries.append((query, params))
        if "b.record_kind=%s" in query:
            assert params == (self.org, self.record_id, "TRANSFER", "TRANSFER", self.cycle_id)
            return {"revision_id": uuid4()} if self.known else None
        if "e.primary_cycle_id=" in query:
            assert "EXISTS(" in query and "b.current_revision_id=r.revision_id" in query
            assert "r.operation<>'VOID'" in query and "l.direction" not in query
            return (
                {"revision_id": uuid4()}
                if (self.downstream if "r.record_id<>" in query else self.own)
                else None
            )
        if "FROM farm.pond_species_alerts" in query:
            return {"version": 2, "cycle_id": self.cycle_id}
        if "UPDATE farm.unit_cycles SET" in query:
            state, void_id, closed, close_id, org, cycle_id, version = params
            assert (org, cycle_id, version) == (self.org, self.cycle_id, self.row["version"])
            self.updates.append(params)
            self.row.update(
                state=state,
                void_record_id=void_id,
                closed_at=closed,
                close_record_id=close_id,
                version=version + 1,
            )
            return dict(self.row)
        if "FROM farm.cycle_lifecycle_events e" in query:
            assert "JOIN farm.record_revisions r" in query and "r.record_id=%s" in query
            return (
                {"event_id": uuid4(), "before_context": {"species_protection": {"version": 2}}}
                if self.journal
                else None
            )
        if "FROM farm.unit_cycles" in query:
            return dict(self.row)
        raise AssertionError(query)

    def all(self, query, params=()):
        self.queries.append((query, params))
        if "cycle_id<>%s" in query:
            assert "state<>'VOIDED'" in query and "closed_at>=" in query
            return [dict(self.other)] if self.other else []
        if "FROM farm.unit_cycles" in query:
            assert "open_record_id=%s" in query
            return [dict(self.row)]
        if "FROM farm.cycle_lifecycle_events e" in query:
            assert "JOIN farm.unit_cycles c" in query and "u.unit_id=c.unit_id" in query
            assert "r.record_id AS trigger_record_id" in query and "u.unit_id=ANY" in query
            return []
        raise AssertionError(query)

    def discrepancy(self, revision, kind, identity, code):
        self.discrepancies.append((revision, kind, identity, code))

    def cycle(self, identity, lock=False):
        assert str(identity) == str(self.cycle_id)
        self.resource("unit", self.unit_id, lock)
        return dict(self.row)

    def insert(self, table, body):
        assert table == "cycle_lifecycle_events"
        assert "unit_id" not in body and "source_record_id" not in body
        self.events.append(deepcopy(body))
        return {"event_id": uuid4(), **body}

    def require(self, permission):
        assert permission == "production.read"

    def scope_sql(self, kind, alias):
        assert (kind, alias) == ("unit", "u")
        return "u.unit_id=ANY(%s::uuid[])", [[self.unit_id]]


def test_removed_known_initial_transfer_voids_cycle_and_appends_one_immutable_state_event():
    tx = LifecycleTx()
    original = deepcopy(tx.row)
    assert cycle_lifecycle.reconcile_removed_opening_cycles(tx, tx.record_id, tx.revision) == {tx.cycle_id}
    assert tx.row["state"] == "VOIDED" and tx.row["void_record_id"] == tx.record_id
    cycle_lifecycle.flush(tx, tx.revision)
    cycle_lifecycle.flush(tx, tx.revision)
    assert len(tx.events) == 1 and len(tx.updates) == 1
    event = tx.events[0]
    assert (event["from_state"], event["to_state"], event["version_before"], event["version_after"]) == (
        "OPEN",
        "VOIDED",
        4,
        5,
    )
    assert event["trigger_revision_id"] == tx.revision["revision_id"] and event["actor_id"] == tx.actor
    assert original["state"] == "OPEN" and event["before_context"].obj["state"] == "OPEN"
    assert not any("photo" in query or "inventory" in query or "balance" in query for query, _ in tx.queries)


def test_zero_balance_or_unknown_opening_without_historical_inbound_proof_never_voids_cycle():
    tx = LifecycleTx(known=False)
    cycle_lifecycle.reconcile_removed_opening_cycles(tx, tx.record_id, tx.revision)
    assert tx.row["state"] == "OPEN" and tx.updates == tx.events == []


@pytest.mark.parametrize("reference", ["IN", "OUT", "PRIMARY_ONLY"])
def test_current_creator_revision_still_referencing_cycle_never_voids_it(reference):
    tx = LifecycleTx(own=reference)
    cycle_lifecycle.reconcile_removed_opening_cycles(tx, tx.record_id, tx.revision)
    assert tx.row["state"] == "OPEN" and tx.updates == tx.events == tx.discrepancies == []


@pytest.mark.parametrize(
    "later", ["STOCK", "SUPPLEMENT", "TRANSFER", "FEED", "OBSERVATION_PRIMARY_ONLY", "CLOSE_PRIMARY_ONLY"]
)
def test_any_later_valid_production_fact_preserved_even_without_quantity_line(later):
    tx = LifecycleTx(downstream=later)
    cycle_lifecycle.reconcile_removed_opening_cycles(tx, tx.record_id, tx.revision)
    assert tx.row["state"] == "OPEN" and tx.updates == tx.events == []
    assert tx.discrepancies[0][3] == "INITIAL_TRANSFER_SOURCE_REMOVED_WITH_FACTS"


def test_lifecycle_derivation_cannot_update_old_target_after_its_scope_is_revoked():
    tx = LifecycleTx()
    tx.denied = True
    with pytest.raises(FarmError) as failure:
        cycle_lifecycle.reconcile_removed_opening_cycles(tx, tx.record_id, tx.revision)
    assert failure.value.status == 403 and tx.updates == tx.events == []


@pytest.mark.parametrize("newer", [False, True])
def test_same_transfer_restores_original_cycle_id_or_preserves_both_rounds_as_conflict(newer):
    tx = LifecycleTx(state="VOIDED", newer=newer)
    other = deepcopy(tx.other)
    result = cycle_lifecycle.restore_opening_cycle(
        tx, None, tx.unit_id, tx.revision["occurred_at"], tx.record_id, tx.revision
    )
    assert result["cycle_id"] == tx.cycle_id and result["state"] == ("CONFLICT" if newer else "OPEN")
    assert result["void_record_id"] is None and tx.other == other
    cycle_lifecycle.flush(tx, tx.revision)
    assert tx.events[0]["action"] == ("RESTORE_CONFLICT" if newer else "AUTO_RESTORE")
    assert len(tx.discrepancies) == (2 if newer else 0)
    if newer:
        issues = production.cycle_date_issues([tx.row, tx.other], [])
        assert all("CYCLE_DATE_OVERLAP" in codes for codes in issues.values())


@pytest.mark.parametrize("missing", ["origin", "journal"])
def test_unproven_old_voided_cycle_is_not_inferred_as_a_restorable_transfer_round(missing):
    tx = LifecycleTx(state="VOIDED", known=missing != "origin", journal=missing != "journal")
    assert (
        cycle_lifecycle.restore_opening_cycle(
            tx, tx.cycle_id, tx.unit_id, tx.revision["occurred_at"], tx.record_id, tx.revision
        )
        is None
    )
    assert tx.row["state"] == "VOIDED" and tx.updates == tx.events == []


def test_explicit_voided_cycle_remains_rejected_without_a_transfer_correction_context():
    tx = LifecycleTx(state="VOIDED")
    with pytest.raises(FarmError) as failure:
        production.cycle_for(tx, tx.cycle_id, tx.unit_id, tx.revision["occurred_at"], tx.record_id, True)
    assert failure.value.code == "DEPENDENCY_VOIDED" and tx.updates == []


def test_unknown_implicit_original_cycle_blocks_automatic_replacement_round_creation():
    tx = LifecycleTx(state="VOIDED", journal=False)
    with pytest.raises(FarmError) as failure:
        production.cycle_for(
            tx,
            None,
            tx.unit_id,
            tx.revision["occurred_at"],
            tx.record_id,
            True,
            opening_revision=tx.revision,
        )
    assert failure.value.code == "VERSION_CONFLICT" and tx.updates == tx.events == []


def test_wrong_trigger_record_or_revision_cannot_bind_lifecycle_audit():
    tx = LifecycleTx()
    with pytest.raises(FarmError):
        cycle_lifecycle.reconcile_removed_opening_cycles(tx, uuid4(), tx.revision)
    assert tx.updates == []
    cycle_lifecycle.reconcile_removed_opening_cycles(tx, tx.record_id, tx.revision)
    with pytest.raises(FarmError):
        cycle_lifecycle.flush(tx, {**tx.revision, "revision_id": uuid4()})
    assert tx.events == []


def test_audit_reads_resolve_identities_from_parents_and_apply_current_pond_scope():
    tx = LifecycleTx()
    assert cycle_lifecycle.read_events(tx, cycle_ids=[tx.cycle_id]) == []


def test_transfer_post_reconciles_opening_after_revision_finish_before_lineage_and_stage(monkeypatch):
    tx = LifecycleTx()
    batch_id, source_cycle_id, source_unit, target_cycle_id, target_unit = [uuid4() for _ in range(5)]
    source = {**tx.row, "cycle_id": source_cycle_id, "unit_id": source_unit}
    target = {**tx.row, "cycle_id": target_cycle_id, "unit_id": target_unit}
    order, destination_contexts = [], []

    def resolve(_tx, cycle_id, _unit_id, _when, _record, *_args, **kwargs):
        if cycle_id == source_cycle_id:
            return source
        destination_contexts.append(kwargs)
        return target

    def reconcile(_tx, _record, _revision, *, kind):
        assert kind == "TRANSFER"
        order.append("reconcile")
        assert order[0] == "finish"
        return set()

    original_all = tx.all
    tx.all = lambda query, params=(): original_all(query, params) if "open_record_id=%s" in query else []
    tx.require = lambda permission: None
    tx.execute = lambda *_args: None
    tx.cycle = lambda *_args: source
    tx.new_revision = lambda *_args, **_kwargs: (tx.record_id, tx.revision)
    tx.insert = lambda table, body: {"line_id": uuid4(), **body}
    tx.balance = lambda *_args: {"count": 100, "weight_kg": None}
    tx.finish = lambda *_args: order.append("finish") or {"record_id": tx.record_id, "revision": 2}
    monkeypatch.setattr(production, "validate_template", lambda *_args: None)
    monkeypatch.setattr(production, "cycle_for", resolve)
    monkeypatch.setattr(production, "reverse", lambda *_args: None)
    monkeypatch.setattr(production, "effective_links", lambda *_args: [{"batch_id": batch_id}])
    monkeypatch.setattr(production, "reconcile_cycle_dates", lambda *_args: False)
    monkeypatch.setattr(cycle_lifecycle, "reconcile_removed_opening_cycles", reconcile)
    monkeypatch.setattr(cycle_lifecycle, "flush", lambda *_args: order.append("audit"))
    monkeypatch.setattr(production, "rebuild_lineage", lambda *_args: order.append("lineage"))
    monkeypatch.setattr(production, "recompute", lambda *_args: order.append("batch"))
    monkeypatch.setattr(production.formulas, "persist", lambda *_args: {})
    monkeypatch.setattr(media, "retry_auto_archive", lambda *_args: None)
    from huahai_iot_farm import species_alerts

    monkeypatch.setattr(species_alerts, "sync_after_production", lambda *_args: order.append("stage"))
    body = ProductionEvent(
        client_command_id=uuid4(),
        event_type="TRANSFER",
        occurred_at=tx.revision["occurred_at"],
        source={"cycle_id": source_cycle_id, "count": "40"},
        destinations=[{"unit_id": target_unit, "count": "40"}],
    )
    production.post(
        tx, body, old={"record_id": tx.record_id, "record_kind": "TRANSFER", "current_revision_id": uuid4()}
    )
    assert order == ["finish", "reconcile", "lineage", "stage", "batch", "audit"]
    assert destination_contexts[0]["opening_revision"] is tx.revision


def test_void_transfer_uses_company_lock_single_finish_related_cycles_and_final_discrepancies(monkeypatch):
    from huahai_iot_farm import species_alerts, warehouse

    tx = LifecycleTx()
    old = {
        "record_id": tx.record_id,
        "record_kind": "TRANSFER",
        "current_revision_id": uuid4(),
        "current_version": 1,
        "operation": "CREATE",
        "occurred_at": tx.revision["occurred_at"],
    }
    order = []
    tx.record = lambda *_args: old
    tx.command = lambda _route, _body, apply: apply()
    tx.require = lambda *_args: None
    tx.execute = lambda query, _params=(): (
        order.append("company_lock") if "pg_advisory_xact_lock" in query else None
    )
    tx.new_revision = lambda *_args, **_kwargs: (tx.record_id, tx.revision)
    tx.finish = lambda *_args: order.append("finish") or {"revision": 2, "discrepancies": []}
    tx.all = lambda query, _params=(): (
        [{"reason_code": "INITIAL_TRANSFER_SOURCE_REMOVED_WITH_FACTS"}]
        if "SELECT * FROM farm.record_discrepancies" in query
        else []
    )
    monkeypatch.setattr(production, "reverse", lambda *_args: order.append("reverse"))
    monkeypatch.setattr(production, "apply_reversals", lambda *_args: None)
    monkeypatch.setattr(production, "void_initial_stock", lambda *_args: None)
    monkeypatch.setattr(warehouse, "reverse", lambda *_args: None)
    monkeypatch.setattr(warehouse, "balance_checks", lambda *_args: None)
    monkeypatch.setattr(
        cycle_lifecycle,
        "reconcile_removed_opening_cycles",
        lambda *_args: order.append("reconcile") or {tx.cycle_id},
    )
    monkeypatch.setattr(production, "rebuild_lineage", lambda *_args: order.append("lineage"))
    monkeypatch.setattr(species_alerts, "sync_after_production", lambda *_args: order.append("stage"))
    monkeypatch.setattr(production, "recompute", lambda *_args: order.append("batch"))

    def dates(_tx, _revision, identities):
        assert identities == {tx.cycle_id}, "本记录更早引入的旧目标也必须重新核对双方日期冲突"
        order.append("dates")
        return False

    monkeypatch.setattr(production, "reconcile_cycle_dates", dates)
    monkeypatch.setattr(cycle_lifecycle, "flush", lambda *_args: order.append("audit"))
    monkeypatch.setattr(media, "retry_auto_archive", lambda *_args: None)
    result = FarmService.void(
        None, tx, tx.record_id, Void(client_command_id=uuid4(), expected_version=1, reason="撤销误记转塘")
    )
    assert order == [
        "company_lock",
        "reverse",
        "finish",
        "reconcile",
        "lineage",
        "stage",
        "batch",
        "dates",
        "audit",
    ]
    assert (
        result["revision"] == 2
        and result["discrepancies"][0]["reason_code"] == "INITIAL_TRANSFER_SOURCE_REMOVED_WITH_FACTS"
    )
