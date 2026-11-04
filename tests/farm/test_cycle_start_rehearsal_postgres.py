"""D02：显式临时审计库内验证日期更正，沿用随机公司 fixture，不调用 seed。"""

from datetime import UTC, datetime
from uuid import uuid4

from test_stock_summary_rehearsal_postgres import stock_audit_tx as stock_audit_tx

from huahai_iot_farm import production
from huahai_iot_farm.models import ProductionEvent, Void
from huahai_iot_farm.service import FarmService


def event(tx, ids, day, kind="STOCK", hour=8, cycle_id=None):
    body = ProductionEvent(
        client_command_id=uuid4(),
        event_type=kind,
        unit_id=ids["unit"],
        cycle_id=cycle_id,
        species_id=ids["species"] if kind == "STOCK" else None,
        count="100" if kind == "STOCK" else None,
        occurred_at=datetime(2026, 10, day, hour, tzinfo=UTC),
    )
    return production.post(tx, body), body


def correct(tx, original, body, when, **changes):
    replacement = body.model_copy(update={"client_command_id": uuid4(), "occurred_at": when, **changes})
    result = production.post(
        tx, replacement, old=tx.record(original["record_id"], True, True), reason="负责人核对首放日期"
    )
    return result, replacement


def test_later_opening_keeps_prior_events_and_records_resolvable_date_difference(stock_audit_tx):
    tx, ids = stock_audit_tx
    first, body = event(tx, ids, 15)
    observed, observation = event(tx, ids, 15, "OBSERVATION", 9, first["cycle_id"])
    changed, changed_body = correct(tx, first, body, datetime(2026, 10, 16, 8, tzinfo=UTC))
    cycle = tx.cycle(first["cycle_id"])
    assert cycle["opened_at"] == changed_body.occurred_at and cycle["state"] == "OPEN"
    assert cycle["date_issue_codes"] == ["EVENT_BEFORE_CYCLE_START"]
    assert tx.record(observed["record_id"])["occurred_at"] == observation.occurred_at
    assert any(row["reason_code"] == "EVENT_BEFORE_CYCLE_START" for row in changed["discrepancies"])
    fixed, _ = correct(tx, first, body, body.occurred_at)
    assert tx.cycle(first["cycle_id"])["date_issue_codes"] == []
    assert tx.one(
        "SELECT status,resolution_revision_id FROM farm.record_discrepancies "
        "WHERE revision_id=%s AND reason_code='EVENT_BEFORE_CYCLE_START'",
        (changed["revision_id"],),
    ) == {"status": "RESOLVED", "resolution_revision_id": fixed["revision_id"]}
    assert tx.record(observed["record_id"])["occurred_at"] == observation.occurred_at


def test_opening_after_close_retains_closed_state_and_batch_completion(stock_audit_tx):
    tx, ids = stock_audit_tx
    first, body = event(tx, ids, 15)
    closed, close_body = event(tx, ids, 15, "CLOSE_CYCLE", 10, first["cycle_id"])
    correct(tx, first, body, datetime(2026, 10, 16, 8, tzinfo=UTC))
    cycle = tx.cycle(first["cycle_id"])
    assert cycle["state"] == "CLOSED" and cycle["closed_at"] == close_body.occurred_at
    assert "CYCLE_START_AFTER_END" in cycle["date_issue_codes"]
    assert (
        tx.one("SELECT status FROM iot.production_batches WHERE batch_id=%s", (first["batch_id"],))["status"]
        == "COMPLETED"
    )
    assert tx.record(closed["record_id"])["occurred_at"] == close_body.occurred_at


def test_earlier_opening_marks_both_rounds_without_merging_and_can_be_corrected(stock_audit_tx):
    tx, ids = stock_audit_tx
    first, _ = event(tx, ids, 1)
    event(tx, ids, 10, "CLOSE_CYCLE", 10, first["cycle_id"])
    second, body = event(tx, ids, 12)
    changed, _ = correct(tx, second, body, datetime(2026, 10, 8, 8, tzinfo=UTC))
    before, after = tx.cycle(first["cycle_id"]), tx.cycle(second["cycle_id"])
    assert before["state"] == "CLOSED" and after["state"] == "OPEN"
    assert before["date_issue_codes"] == after["date_issue_codes"] == ["CYCLE_DATE_OVERLAP"]
    overlap_ids = {
        row["resource_id"] for row in changed["discrepancies"] if row["reason_code"] == "CYCLE_DATE_OVERLAP"
    }
    assert overlap_ids == {first["cycle_id"], second["cycle_id"]}
    assert (
        tx.one("SELECT status FROM iot.production_batches WHERE batch_id=%s", (first["batch_id"],))["status"]
        == "COMPLETED"
    )
    correct(tx, second, body, body.occurred_at)
    assert (
        tx.cycle(first["cycle_id"])["date_issue_codes"]
        == tx.cycle(second["cycle_id"])["date_issue_codes"]
        == []
    )


def test_voiding_prior_event_reconciles_existing_start_date_difference(stock_audit_tx):
    tx, ids = stock_audit_tx
    first, body = event(tx, ids, 15)
    observed, _ = event(tx, ids, 15, "OBSERVATION", 9, first["cycle_id"])
    correct(tx, first, body, datetime(2026, 10, 16, 8, tzinfo=UTC))
    assert tx.cycle(first["cycle_id"])["date_issue_codes"] == ["EVENT_BEFORE_CYCLE_START"]
    FarmService.void(
        None,
        tx,
        observed["record_id"],
        Void(client_command_id=uuid4(), expected_version=1, reason="原现场观察完全误填"),
    )
    assert tx.cycle(first["cycle_id"])["date_issue_codes"] == []
    assert tx.record(observed["record_id"])["operation"] == "VOID"


def test_mixed_additional_stock_does_not_move_round_opened_by_other_source(stock_audit_tx):
    tx, ids = stock_audit_tx
    first, first_body = event(tx, ids, 1)
    second, body = event(tx, ids, 2, cycle_id=first["cycle_id"])
    changed, _ = correct(tx, second, body, datetime(2026, 10, 3, 8, tzinfo=UTC))
    assert tx.cycle(first["cycle_id"])["opened_at"] == first_body.occurred_at
    assert not tx.all(
        "SELECT * FROM farm.cycle_start_revisions WHERE trigger_revision_id=%s", (changed["revision_id"],)
    )
