"""养殖重做：投喂先记后核销。"""

from uuid import uuid4

from test_farm_postgres import (  # noqa: F401  复用专用库夹具
    I,
    ORG_PATH,
    clients,
    command,
    database,
    post,
    stock,
)


def unit_of(clients, s):
    return clients["farmer"].get(ORG_PATH + f"/batches/{s['batch_id']}").json()["data"]["cycles"][0]["unit_id"]


def feed_kg(clients, unit_id):
    rows = clients["farmer"].get(ORG_PATH + f"/units/{unit_id}/daily-totals").json()["data"]["items"]
    return next(row for row in rows if row["event_type"] == "FEED")["feed_kg"]


def quick_feed(clients, s, kg, hour=9, **item):
    body = command(
        event_type="FEED",
        cycle_id=s["cycle_id"],
        occurred_at=f"2026-10-15T{hour:02d}:00:00+08:00",
        feed_items=[{"feed_name": "膨化料", "quantity_kg": kg, **item}],
    )
    return post(clients["farmer"], "/production/events", body), body


def test_quick_feed_saves_without_lot_and_counts_in_daily_total(clients):
    s, _ = stock(clients)
    u = unit_of(clients, s)
    created, body = quick_feed(clients, s, "12.5")
    assert created["record_id"]
    assert post(clients["farmer"], "/production/events", body)["replayed"]
    assert feed_kg(clients, u) == "12.500"


def test_quick_feed_rejects_product_from_other_company(clients):
    s, _ = stock(clients)
    response = clients["farmer"].post(
        ORG_PATH + "/production/events",
        json=command(
            event_type="FEED",
            cycle_id=s["cycle_id"],
            occurred_at="2026-10-15T09:00:00+08:00",
            feed_items=[{"product_id": str(uuid4()), "quantity_kg": "5"}],
        ),
    )
    assert response.status_code == 422, response.text


def test_quick_feed_requires_amount_and_name(clients):
    s, _ = stock(clients)
    for item in ({"quantity_kg": "5"}, {"feed_name": "膨化料", "quantity_kg": "0"}):
        response = clients["farmer"].post(
            ORG_PATH + "/production/events",
            json=command(
                event_type="FEED", cycle_id=s["cycle_id"], occurred_at="2026-10-15T09:00:00+08:00", feed_items=[item]
            ),
        )
        assert response.status_code == 422, response.text


def test_reconcile_by_correction_moves_quantity_to_issue_without_double_count(clients):
    s, _ = stock(clients)
    u = unit_of(clients, s)
    created, _ = quick_feed(clients, s, "20")
    issued = post(
        clients["farmer"],
        "/inventory/documents",
        command(
            document_type="ISSUE",
            occurred_at="2026-10-15T08:00:00+08:00",
            lines=[{"lot_id": I["lot_id"], "quantity_kg": "100", "from_warehouse_id": I["base_warehouse_id"], "recipient_unit_id": u}],
        ),
    )
    payload = clients["farmer"].get(ORG_PATH + f"/records/{created['record_id']}").json()["data"]["payload"]
    assert payload["feed_items"][0]["quantity_kg"] == "20.000"
    payload.pop("feed_items")
    payload["feeds"] = [
        {
            "issue_line_id": issued["line_ids"][0],
            "source_binding_revision_id": issued["revision_id"],
            "lot_id": I["lot_id"],
            "quantity_kg": "20",
        }
    ]
    post(
        clients["farmer"],
        f"/records/{created['record_id']}/corrections",
        command(expected_version=1, reason="饲料核销", production=payload),
        200,
    )
    assert feed_kg(clients, u) == "20.000"
