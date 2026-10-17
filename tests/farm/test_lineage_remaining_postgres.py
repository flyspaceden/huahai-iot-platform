"""补齐混塘再流转、迟到补苗恢复的组合证据；只访问显式一次性审计库。"""

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

from test_stock_summary_rehearsal_postgres import stock_audit_tx as stock_audit_tx

from huahai_iot_farm import production
from huahai_iot_farm.models import ProductionEvent
from huahai_iot_farm.service import FarmService


def unit(tx, ids, name):
    return tx.insert(
        "production_units",
        {
            "unit_id": uuid4(),
            "organization_id": tx.org,
            "station_id": ids["station"],
            "group_id": ids["group"],
            "unit_type": "POND",
            "name": name,
            "created_by": tx.actor,
        },
    )["unit_id"]


def event(tx, kind, day, hour=8, **values):
    body = ProductionEvent(
        client_command_id=uuid4(),
        event_type=kind,
        occurred_at=datetime(2026, 10, day, hour, tzinfo=UTC),
        **values,
    )
    return tx.command("production/events", body, lambda: production.post(tx, body)), body


def batch(tx, identifier):
    return tx.one("SELECT * FROM iot.production_batches WHERE batch_id=%s", (identifier,))


def test_two_origins_mix_then_transfer_preserves_sources_without_splitting_mortality_or_harvest(
    stock_audit_tx, tmp_path
):
    tx, ids = stock_audit_tx
    a, b, c, d = ids["unit"], unit(tx, ids, "组合B塘"), unit(tx, ids, "组合C塘"), unit(tx, ids, "组合D塘")
    first, _ = event(
        tx,
        "STOCK",
        1,
        unit_id=a,
        species_id=ids["species"],
        count="100",
        supplier_name="来源甲",
        source_reference="P03-ORIGIN-A",
    )
    second, _ = event(
        tx,
        "STOCK",
        2,
        unit_id=b,
        species_id=ids["species"],
        count="80",
        supplier_name="来源乙",
        source_reference="P03-ORIGIN-B",
    )
    event(
        tx,
        "TRANSFER",
        3,
        source={"cycle_id": first["cycle_id"], "count": "40"},
        destinations=[{"unit_id": c, "count": "40"}],
    )
    event(
        tx,
        "TRANSFER",
        3,
        9,
        source={"cycle_id": second["cycle_id"], "count": "30"},
        destinations=[{"unit_id": c, "count": "30"}],
    )
    service = FarmService(None, private_storage_root=tmp_path)
    mixed = service.workspace(tx, c)
    cycle_c = mixed["current_cycle"]["cycle_id"]
    assert mixed["quantity"]["count"] == Decimal(70)
    assert {row["batch_id"] for row in mixed["source_batches"]} == {first["batch_id"], second["batch_id"]}
    losses = [
        event(tx, "MORTALITY", 4, cycle_id=cycle_c, count="5")[0],
        event(tx, "HARVEST", 4, 9, cycle_id=cycle_c, count="10")[0],
        event(tx, "HARVEST", 4, 10, cycle_id=cycle_c, count="7")[0],
    ]
    event(
        tx,
        "TRANSFER",
        5,
        source={"cycle_id": cycle_c, "count": "20"},
        destinations=[{"unit_id": d, "count": "20"}],
    )
    mixed, downstream = service.workspace(tx, c), service.workspace(tx, d)
    assert [service.workspace(tx, u)["quantity"]["count"] for u in [a, b, c, d]] == [60, 50, 28, 20]
    expected_sources = {
        first["batch_id"]: (date(2026, 10, 1), "来源甲", "P03-ORIGIN-A", Decimal(100)),
        second["batch_id"]: (date(2026, 10, 2), "来源乙", "P03-ORIGIN-B", Decimal(80)),
    }
    for workspace in [mixed, downstream]:
        assert workspace["quantity"]["source_precision"] == "UNIT_CYCLE_ONLY"
        assert workspace["source_context"]["state"] == "KNOWN"
        assert {row["batch_id"] for row in workspace["source_batches"]} == set(expected_sources)
        assert {
            row["batch_id"]: (
                row["arrival_business_date"],
                row["supplier_name"],
                row["source_reference"],
                row["initial_count"],
            )
            for row in workspace["source_intakes"]
        } == expected_sources
    # 真实出塘行和数量账只记在C塘；不生成A/B来源或原塘的死亡/捕捞分摊。
    revisions = [row["revision_id"] for row in losses]
    entries = tx.all(
        "SELECT cycle_id,count_delta FROM farm.unit_quantity_entries "
        "WHERE revision_id=ANY(%s::uuid[]) ORDER BY count_delta",
        (revisions,),
    )
    assert entries == [{"cycle_id": cycle_c, "count_delta": Decimal(value)} for value in [-10, -7, -5]]
    assert all(batch(tx, identifier)["current_quantity"] is None for identifier in expected_sources)
    harvest = next(row for row in mixed["daily_totals"] if row["event_type"] == "HARVEST")
    assert harvest["event_count"] == 2 and harvest["count"] == Decimal(17)
    for origin in [a, b]:
        assert not any(row["event_type"] in {"MORTALITY", "HARVEST"} for row in service.daily(tx, origin))


def test_completed_origin_late_supplement_into_another_active_round_reopens_once_with_evidence(
    stock_audit_tx, tmp_path
):
    tx, ids = stock_audit_tx
    first, _ = event(
        tx,
        "STOCK",
        1,
        unit_id=ids["unit"],
        species_id=ids["species"],
        count="100",
        supplier_name="首次来源",
        source_reference="P06-FIRST",
    )
    target_unit = unit(tx, ids, "迟到补苗目标塘")
    resident, _ = event(tx, "STOCK", 2, unit_id=target_unit, species_id=ids["species"], count="50")
    event(tx, "CLOSE_CYCLE", 10, cycle_id=first["cycle_id"])
    assert batch(tx, first["batch_id"])["status"] == "COMPLETED"
    assert tx.cycle(resident["cycle_id"])["state"] == "OPEN"
    late, body = event(
        tx,
        "SUPPLEMENT",
        5,
        cycle_id=resident["cycle_id"],
        batch_id=first["batch_id"],
        count="20",
        supplier_name="本次补苗来源",
        source_reference="P06-LATE-INTAKE",
    )
    assert late["effect_status"] == "POSTED" and late["review_status"] == "PENDING"
    assert any(row["reason_code"] == "LATE_DESTINATION_REOPENED" for row in late["discrepancies"])
    assert batch(tx, first["batch_id"])["status"] == "ACTIVE"
    assert batch(tx, first["batch_id"])["end_date"] is None
    assert tx.cycle(first["cycle_id"])["state"] == "CLOSED"
    lifecycle = tx.one(
        "SELECT * FROM farm.batch_lifecycle_events WHERE batch_id=%s AND trigger_revision_id=%s",
        (first["batch_id"], late["revision_id"]),
    )
    assert lifecycle["action"] == "AUTO_REOPEN" and lifecycle["reason_code"] == "LATE_NEW_DESTINATION"
    assert {str(row["cycle_id"]): row["state"] for row in lifecycle["relevant_cycles"]} == {
        str(first["cycle_id"]): "CLOSED",
        str(resident["cycle_id"]): "OPEN",
    }
    intakes = tx.all(
        "SELECT intake_kind,supplier_name,source_reference,arrival_at FROM farm.batch_intakes "
        "WHERE batch_id=%s ORDER BY arrival_at",
        (first["batch_id"],),
    )
    assert intakes == [
        {
            "intake_kind": "STOCK",
            "supplier_name": "首次来源",
            "source_reference": "P06-FIRST",
            "arrival_at": datetime(2026, 10, 1, 8, tzinfo=UTC),
        },
        {
            "intake_kind": "SUPPLEMENT",
            "supplier_name": "本次补苗来源",
            "source_reference": "P06-LATE-INTAKE",
            "arrival_at": body.occurred_at,
        },
    ]
    replay = tx.command("production/events", body, lambda: production.post(tx, body))
    assert replay["replayed"] is True and str(replay["record_id"]) == str(late["record_id"])
    service = FarmService(None, private_storage_root=tmp_path)
    target = service.workspace(tx, target_unit)
    assert target["quantity"]["count"] == Decimal(70)
    assert {row["batch_id"] for row in target["source_batches"]} == {first["batch_id"], resident["batch_id"]}
    assert len(target["source_intakes"]) == 2
    assert (
        tx.one("SELECT count(*) AS n FROM farm.batch_intakes WHERE batch_id=%s", (first["batch_id"],))["n"]
        == 2
    )
    assert (
        tx.one(
            "SELECT count(*) AS n FROM farm.batch_lifecycle_events "
            "WHERE batch_id=%s AND action='AUTO_REOPEN'",
            (first["batch_id"],),
        )["n"]
        == 1
    )
