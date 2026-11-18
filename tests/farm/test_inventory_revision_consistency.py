"""全新 UUID 公司演练仓库更正/撤销；复用严格专库守卫，不 seed 既有公司。"""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401


@pytest.fixture
def inventory(request):
    ids, _, _, clients, base, post, _ = request.getfixturevalue("isolated_scene")
    company = post("/warehouses", {"name": "独立总仓", "warehouse_type": "COMPANY"})["warehouse_id"]
    warehouse = post("/warehouses", {"name": "独立基地仓", "warehouse_type": "BASE", "station_id": ids["a"]})[
        "warehouse_id"
    ]
    product = post("/feed-products", {"name": "独立测试饲料", "brand": "测试"})["product_id"]
    lots = [
        post("/feed-lots", {"product_id": product, "lot_number": f"独立批号-{n}"})["lot_id"] for n in range(2)
    ]

    def document(kind, quantity="100", lot=None, **directions):
        return post(
            "/inventory/documents",
            {
                "document_type": kind,
                "occurred_at": datetime.now(UTC).isoformat(),
                "lines": [{"lot_id": lot or lots[0], "quantity_kg": quantity, **directions}],
            },
        )

    def void(record):
        return post(
            f"/records/{record['record_id']}/voids", {"expected_version": 1, "reason": "现场记录有误"}, 200
        )

    def correct(record, **changes):
        response = clients[0].get(base + f"/records/{record['record_id']}")
        assert response.status_code == 200, response.text
        payload = response.json()["data"]["payload"]
        payload["lines"][0].update(changes)
        payload["client_command_id"] = str(uuid4())
        return post(
            f"/records/{record['record_id']}/corrections",
            {
                "expected_version": 1,
                "reason": "更正现场单据",
                "inventory": payload,
            },
            200,
        )

    return ids, clients[0], base, post, company, warehouse, lots, document, void, correct


def negative_warehouses(result):
    return {
        str(d["resource_id"]): Decimal(d["recorded_value"])
        for d in result["discrepancies"]
        if d["reason_code"] == "WAREHOUSE_BALANCE_NEGATIVE"
    }


def test_void_consumed_purchase_keeps_reversal_and_flags_negative_warehouse(inventory):
    ids, client, base, _, _, warehouse, lots, document, void, _ = inventory
    purchase = document("PURCHASE", to_warehouse_id=warehouse)
    document("ISSUE", from_warehouse_id=warehouse, recipient_unit_id=ids["ua"])
    result = void(purchase)
    assert negative_warehouses(result) == {warehouse: Decimal("-100")}
    ledger = client.get(base + "/inventory/ledger", params={"revision_id": result["revision_id"]}).json()[
        "data"
    ]["items"]
    assert len(ledger) == 1 and ledger[0]["effect"] == "REVERSE"
    assert ledger[0]["lot_id"] == lots[0] and Decimal(ledger[0]["quantity_delta_kg"]) == -100


@pytest.mark.parametrize("change", ["warehouse", "lot"])
def test_purchase_correction_checks_old_warehouse_and_lot(inventory, change):
    ids, _, _, _, company, warehouse, lots, document, _, correct = inventory
    purchase = document("PURCHASE", to_warehouse_id=warehouse)
    document("ISSUE", from_warehouse_id=warehouse, recipient_unit_id=ids["ua"])
    changes = {"to_warehouse_id": company} if change == "warehouse" else {"lot_id": lots[1]}
    result = correct(purchase, **changes)
    assert negative_warehouses(result) == {warehouse: Decimal("-100")}


def test_same_balance_correction_does_not_flag_transient_reversal(inventory):
    ids, _, _, _, _, warehouse, _, document, _, correct = inventory
    purchase = document("PURCHASE", to_warehouse_id=warehouse)
    document("ISSUE", from_warehouse_id=warehouse, recipient_unit_id=ids["ua"])
    assert not negative_warehouses(correct(purchase, quantity_kg="100"))


def test_void_consumed_transfer_checks_both_warehouses(inventory):
    ids, _, _, _, company, warehouse, _, document, void, _ = inventory
    document("PURCHASE", to_warehouse_id=company)
    transfer = document("TRANSFER", from_warehouse_id=company, to_warehouse_id=warehouse)
    document("ISSUE", from_warehouse_id=warehouse, recipient_unit_id=ids["ua"])
    assert negative_warehouses(void(transfer)) == {warehouse: Decimal("-100")}


def test_void_return_after_reissue_flags_final_warehouse_balance(inventory):
    ids, _, _, _, _, warehouse, _, document, void, _ = inventory
    document("PURCHASE", to_warehouse_id=warehouse)
    issue = document("ISSUE", from_warehouse_id=warehouse, recipient_unit_id=ids["ua"])
    returned = document(
        "RETURN",
        "20",
        to_warehouse_id=warehouse,
        return_issue_line_id=issue["line_ids"][0],
        return_issue_revision_id=issue["revision_id"],
    )
    document("ISSUE", "20", from_warehouse_id=warehouse, recipient_unit_id=ids["ua"])
    assert negative_warehouses(void(returned)) == {warehouse: Decimal("-20")}


@pytest.mark.parametrize("downstream", ["allocation", "return"])
def test_changed_issue_marks_frozen_allocation_or_return_binding(inventory, downstream):
    ids, _, _, post, _, warehouse, lots, document, _, correct = inventory
    document("PURCHASE", to_warehouse_id=warehouse)
    issued = document("ISSUE", from_warehouse_id=warehouse, recipient_group_id=ids["ga"])
    if downstream == "allocation":
        post(
            "/material-allocations",
            {
                "issue_line_id": issued["line_ids"][0],
                "source_binding_revision_id": issued["revision_id"],
                "occurred_at": datetime.now(UTC).isoformat(),
                "allocations": [{"unit_id": ids["ua"], "quantity_kg": "20"}],
            },
        )
    else:
        document(
            "RETURN",
            "20",
            to_warehouse_id=warehouse,
            return_issue_line_id=issued["line_ids"][0],
            return_issue_revision_id=issued["revision_id"],
        )
    result = correct(issued, lot_id=lots[1])
    assert any(d["reason_code"] == "SOURCE_BINDING_CHANGED" for d in result["discrepancies"])


@pytest.mark.parametrize("change", ["lot", "recipient", "quantity"])
def test_issue_correction_marks_only_changed_source_identity(inventory, change):
    ids, client, base, post, _, warehouse, lots, document, _, correct = inventory
    document("PURCHASE", to_warehouse_id=warehouse)
    issued = document("ISSUE", from_warehouse_id=warehouse, recipient_unit_id=ids["ua"])
    feed = post(
        "/production/events",
        {
            "event_type": "FEED",
            "occurred_at": datetime.now(UTC).isoformat(),
            "unit_id": ids["ua"],
            "feeds": [
                {
                    "issue_line_id": issued["line_ids"][0],
                    "source_binding_revision_id": issued["revision_id"],
                    "lot_id": lots[0],
                    "quantity_kg": "20",
                }
            ],
        },
    )
    other = post("/units", {"name": "同基地第二塘", "unit_type": "POND", "group_id": ids["ga"]})["unit_id"]
    changes = (
        {"lot_id": lots[1]}
        if change == "lot"
        else ({"recipient_unit_id": other} if change == "recipient" else {"quantity_kg": "90"})
    )
    result = correct(issued, **changes)
    conflicts = [d for d in result["discrepancies"] if d["reason_code"] == "SOURCE_BINDING_CHANGED"]
    assert bool(conflicts) is (change != "quantity")
    response = client.get(
        base + "/material-destination-summary", params={"issue_line_id": issued["line_ids"][0]}
    )
    assert response.status_code == 200, response.text
    summary = response.json()["data"]["items"][0]
    assert summary["source_binding_changed"] is (change != "quantity")
    assert Decimal(summary["used_kg"]) == 20
    original = client.get(base + f"/records/{feed['record_id']}").json()["data"]["payload"]["feeds"][0]
    assert original["source_binding_revision_id"] == issued["revision_id"] and original["lot_id"] == lots[0]


@pytest.mark.parametrize("downstream", ["feed", "return"])
def test_changed_recipient_summary_cannot_read_other_unit_by_old_binding(inventory, request, downstream):
    ids, _, base, post, _, warehouse, lots, document, _, correct = inventory
    _, owner_path, _, clients, _, _, _ = request.getfixturevalue("isolated_scene")
    other = post("/units", {"name": "更正后接收塘", "unit_type": "POND", "group_id": ids["ga"]})["unit_id"]
    document("PURCHASE", to_warehouse_id=warehouse)
    issued = document("ISSUE", from_warehouse_id=warehouse, recipient_unit_id=ids["ua"])
    if downstream == "return":
        document(
            "RETURN", "20", to_warehouse_id=warehouse,
            return_issue_line_id=issued["line_ids"][0],
            return_issue_revision_id=issued["revision_id"],
        )
    else:
        post(
            "/production/events",
            {
                "event_type": "FEED",
                "occurred_at": datetime.now(UTC).isoformat(),
                "unit_id": ids["ua"],
                "feeds": [
                    {
                        "issue_line_id": issued["line_ids"][0],
                        "source_binding_revision_id": issued["revision_id"],
                        "lot_id": lots[0],
                        "quantity_kg": "20",
                    }
                ],
            },
        )
    correct(issued, recipient_unit_id=other)
    peer = clients[1]

    def scopes(unit_ids):
        with psycopg.connect(owner_path.read_text().strip()) as owner:
            membership = owner.execute(
                "SELECT membership_id FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
                (ids["org"], ids["peer"]),
            ).fetchone()[0]
            owner.execute(
                "UPDATE farm.member_scopes SET valid_until=now() WHERE membership_id=%s", (membership,)
            )
            for unit_id in unit_ids:
                owner.execute(
                    "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
                    "VALUES(%s,%s,%s,%s)",
                    (ids["org"], membership, unit_id, ids["user"]),
                )

    for allowed in [[ids["ua"]], [other]]:
        scopes(allowed)
        response = peer.get(
            base + "/material-destination-summary", params={"issue_line_id": issued["line_ids"][0]}
        )
        assert response.status_code == 404, response.text
        listed = peer.get(base + "/material-destination-summary")
        assert listed.status_code == 200 and listed.json()["data"]["items"] == []
    scopes([ids["ua"], other])
    visible = peer.get(
        base + "/material-destination-summary", params={"issue_line_id": issued["line_ids"][0]}
    )
    assert visible.status_code == 200, visible.text
    summary = visible.json()["data"]["items"][0]
    assert summary["source_binding_changed"]
    assert Decimal(summary["used_kg" if downstream == "feed" else "returned_kg"]) == 20


@pytest.mark.parametrize("original_recipient", ["unit", "group"])
def test_direct_return_stays_with_frozen_issue_recipient_after_correction(inventory, original_recipient):
    ids, client, base, post, _, warehouse, _, document, _, correct = inventory
    other = post("/units", {"name": "更正后接收塘", "unit_type": "POND", "group_id": ids["ga"]})["unit_id"]
    document("PURCHASE", to_warehouse_id=warehouse)
    destination = {"recipient_unit_id": ids["ua"]} if original_recipient == "unit" else {"recipient_group_id": ids["ga"]}
    issued = document("ISSUE", from_warehouse_id=warehouse, **destination)
    returned = document(
        "RETURN", "20", to_warehouse_id=warehouse,
        return_issue_line_id=issued["line_ids"][0],
        return_issue_revision_id=issued["revision_id"],
    )
    original_return = client.get(base + f"/records/{returned['record_id']}").json()["data"]

    def read():
        response = client.get(base + "/material-destination-summary", params={"issue_line_id": issued["line_ids"][0]})
        assert response.status_code == 200, response.text
        return response.json()["data"]["items"][0]

    before = read()
    assert Decimal(before["returned_kg"]) == 20 and Decimal(before["unused_kg"]) == 80
    if original_recipient == "unit":
        assert len(before["units"]) == 1 and Decimal(before["units"][0]["returned_kg"]) == 20
    else:
        assert before["units"] == []
    corrected = correct(issued, recipient_group_id=None, recipient_unit_id=other)
    state = read()
    units = {row["unit_id"]: row for row in state["units"]}
    assert state["source_binding_changed"]
    assert Decimal(state["returned_kg"]) == 20 and Decimal(state["unused_kg"]) == 80
    assert Decimal(units[other]["received_kg"]) == 100
    assert Decimal(units[other]["returned_kg"]) == 0 and Decimal(units[other]["unused_kg"]) == 100
    if original_recipient == "unit":
        assert Decimal(units[ids["ua"]]["received_kg"]) == 0
        assert Decimal(units[ids["ua"]]["returned_kg"]) == 20
        assert Decimal(units[ids["ua"]]["unused_kg"]) == -20
        assert sum(Decimal(row["unused_kg"]) for row in state["units"]) == Decimal(state["unused_kg"])
        assert any(d["reason_code"] == "MATERIAL_USE_EXCEEDS_ALLOCATION" and d["resource_id"] == ids["ua"] for d in corrected["discrepancies"])
    else:
        assert set(units) == {other}, "组未分配退料不能变成更正后塘的退料"
    after_return = client.get(base + f"/records/{returned['record_id']}").json()["data"]
    assert after_return["current_revision"] == original_return["current_revision"]
    assert after_return["inventory_lines"] == original_return["inventory_lines"]


@pytest.mark.parametrize("kind", ["PURCHASE", "TRANSFER"])
def test_inventory_reader_cannot_use_non_issue_line_as_destination_summary(inventory, request, kind):
    _, _, base, _, company, warehouse, _, document, _, _ = inventory
    _, _, _, clients, _, _, _ = request.getfixturevalue("isolated_scene")
    purchased = document("PURCHASE", to_warehouse_id=company)
    record = (
        purchased
        if kind == "PURCHASE"
        else document("TRANSFER", from_warehouse_id=company, to_warehouse_id=warehouse)
    )
    response = clients[1].get(
        base + "/material-destination-summary", params={"issue_line_id": record["line_ids"][0]}
    )
    assert response.status_code == 404, response.text


def test_direct_pond_return_does_not_reduce_new_groups_unallocated_feed(inventory):
    ids, client, base, _, _, warehouse, _, document, _, correct = inventory
    document("PURCHASE", to_warehouse_id=warehouse)
    issue = document("ISSUE", from_warehouse_id=warehouse, recipient_unit_id=ids["ua"])
    document("RETURN", "20", to_warehouse_id=warehouse, return_issue_line_id=issue["line_ids"][0],
             return_issue_revision_id=issue["revision_id"])
    correct(issue, recipient_unit_id=None, recipient_group_id=ids["ga"])
    response = client.get(base + "/material-destination-summary", params={"issue_line_id": issue["line_ids"][0]})
    assert response.status_code == 200, response.text
    summary = response.json()["data"]["items"][0]
    assert Decimal(summary["unused_kg"]) == 80
    assert Decimal(summary["unallocated_kg"]) == 100
    assert [(unit["unit_id"], Decimal(unit["returned_kg"])) for unit in summary["units"]] == [(ids["ua"], 20)]
