"""仅delivery独占窗口：真实API LOGIN创建全部生产/库存事实。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from test_opening_corrections_postgres import opening_scene  # noqa: F401


@pytest.fixture
def scene(request):
    s, ids = request.getfixturevalue("opening_scene")
    s.audit = []
    request.node.user_properties.append(("checkpoints", s.audit))
    return s, ids


def post(s, path, body, expected=201):
    return s.expect(s.client.post(s.base + path, json={"client_command_id": str(uuid4()), **body}), expected)


def daily(s, unit):
    return s.get(f"/units/{unit}/daily-totals")["items"]


@pytest.mark.parametrize("first,second,expected", [
    (("200", "4"), (None, "1"), (None, "5.000", "200.000", "5.000", False, True)),
    (("200", "4"), ("50", None), ("250.000", None, "250.000", "4.000", True, False)),
    ((None, "4"), (None, "1"), (None, "5.000", None, "5.000", False, True)),
])
def test_daily_mixed_and_all_unknown_are_not_complete_totals(scene, first, second, expected):
    s, _ = scene
    stock, _ = s.event("STOCK", 1, count="1000", weight_kg="20")
    target = s.add_unit()
    for count, weight in (first, second):
        s.event("TRANSFER", 2, source={"cycle_id": stock["cycle_id"], "count": count, "weight_kg": weight},
                destinations=[{"unit_id": target, "count": count, "weight_kg": weight}])
    row = daily(s, target)[0]
    keys = ("count", "weight_kg", "known_count", "known_weight_kg", "count_is_complete", "weight_is_complete")
    assert tuple(row[key] for key in keys) == expected
    assert row["event_count"] == 2 and row["direction"] == "IN"
    balance = s.get(f"/units/{target}/workspace")["quantity"]
    assert balance["count"] == expected[0] and balance["weight_kg"] == expected[1]
    assert balance["known_count_delta"] == expected[2]
    s.audit.append({"daily": row, "quantity": balance})


def test_daily_correction_day_unit_direction_and_void_keep_current_facts_only(scene):
    s, _ = scene
    stock, _ = s.event("STOCK", 1, count="1000", weight_kg="20")
    b, c = s.add_unit(), s.add_unit()
    first, _ = s.event("TRANSFER", 2,
                       source={"cycle_id": stock["cycle_id"], "count": "200", "weight_kg": "4"},
                       destinations=[{"unit_id": b, "count": "200", "weight_kg": "4"}])
    second, body = s.event("TRANSFER", 2, source={"cycle_id": stock["cycle_id"], "weight_kg": "1"},
                           destinations=[{"unit_id": b, "weight_kg": "1"}])
    s.correct(second, body, source={"cycle_id": stock["cycle_id"], "count": "50", "weight_kg": "1"},
              destinations=[{"unit_id": b, "count": "50", "weight_kg": "1"}])
    row = daily(s, b)[0]
    assert row["count"] == row["known_count"] == "250.000" and row["count_is_complete"] is True
    assert row["event_count"] == 2
    current = s.get(f"/records/{second['record_id']}")["payload"]
    corrected, command = s.correct(second, current, occurred_at="2026-10-03T08:00:00Z",
                                   destinations=[{"unit_id": c, "count": "50", "weight_kg": "1"}])
    replay = post(s, f"/records/{second['record_id']}/corrections", command, 200)
    assert replay["replayed"] is True and replay["revision_id"] == corrected["revision_id"]
    assert [(r["business_date"], r["count"], r["direction"]) for r in daily(s, b)] == [
        ("2026-10-02", "200.000", "IN"),
    ]
    assert [(r["business_date"], r["count"], r["direction"]) for r in daily(s, c)] == [
        ("2026-10-03", "50.000", "IN"),
    ]
    source = [r for r in daily(s, s.unit) if r["event_type"] == "TRANSFER"]
    assert [(r["business_date"], r["count"], r["direction"]) for r in source] == [
        ("2026-10-03", "50.000", "OUT"), ("2026-10-02", "200.000", "OUT"),
    ]
    post(s, f"/records/{first['record_id']}/voids", {"expected_version": 1, "reason": "撤销最初误转"}, 200)
    assert daily(s, b) == []
    balance = s.get(f"/units/{b}/workspace")["quantity"]
    assert balance["count"] == balance["weight_kg"] == "0.000"
    s.audit.append({"b_daily_after_void": daily(s, b), "b_quantity": balance,
                    "source_daily": daily(s, s.unit), "c_daily": daily(s, c)})


def test_real_zero_balance_is_preserved_and_zero_actual_input_is_not_a_fake_fact(scene):
    s, _ = scene
    stock, _ = s.event("STOCK", 1, count="200", weight_kg="4")
    s.event("HARVEST", 2, cycle_id=stock["cycle_id"], count="200", weight_kg="4")
    balance = s.get(f"/units/{s.unit}/workspace")["quantity"]
    assert balance["count"] == balance["weight_kg"] == "0.000"
    assert balance["count_is_complete"] is balance["weight_is_complete"] is True
    response = s.client.post(s.base + "/production/events", json={
        "client_command_id": str(uuid4()), "event_type": "HARVEST", "unit_id": s.unit,
        "occurred_at": "2026-10-02T08:00:00Z", "count": "0", "weight_kg": "0",
    })
    assert response.status_code == 422
    rows = daily(s, s.unit)
    assert len(rows) == 2 and all(r["event_count"] == 1 for r in rows)
    s.audit.append({"quantity": balance, "daily": rows, "zero_input_status": 422})


def inventory(s, ids, group=False):
    warehouse = post(s, "/warehouses", {"name": "日统计时序合成基地仓", "warehouse_type": "BASE",
                                       "station_id": ids["a"]})["warehouse_id"]
    product = post(s, "/feed-products", {"name": "时序合成饲料", "brand": "测试"})["product_id"]
    lot = post(s, "/feed-lots", {"product_id": product, "lot_number": "TIME-" + str(uuid4())[:8]})["lot_id"]
    post(s, "/inventory/documents", {
        "document_type": "PURCHASE", "occurred_at": datetime.now(UTC).isoformat(),
        "lines": [{"lot_id": lot, "quantity_kg": "1000", "to_warehouse_id": warehouse}],
    })
    when = datetime.now(UTC)
    issued = post(s, "/inventory/documents", {"document_type": "ISSUE", "occurred_at": when.isoformat(),
        "lines": [{"lot_id": lot, "quantity_kg": "100", "from_warehouse_id": warehouse,
                   **({"recipient_group_id": ids["ga"]} if group else {"recipient_unit_id": s.unit})}]})
    use = {"issue_line_id": issued["line_ids"][0], "source_binding_revision_id": issued["revision_id"],
           "lot_id": lot, "quantity_kg": "10"}
    return warehouse, issued, when, use


def inventory_state(s, warehouse, issue_line):
    row = s.get(f"/material-destination-summary?issue_line_id={issue_line}")["items"][0]
    balances = s.get(f"/inventory/balances?warehouse_id={warehouse}")["items"]
    assert len(balances) == 1 and Decimal(balances[0]["quantity_kg"]) == 900
    assert Decimal(row["used_kg"]) == 10 and Decimal(row["unused_kg"]) == 90
    return {"summary": row, "balances": balances}


def test_feed_before_issue_posts_marks_and_correction_resolves_without_double_stock(scene):
    s, ids = scene
    stock, _ = s.event("STOCK", 1)
    store, issue, at, use = inventory(s, ids)
    feed, body = s.event("FEED", 2, occurred_at=(at - timedelta(seconds=1)).isoformat(),
                         cycle_id=stock["cycle_id"], feeds=[use])
    assert feed["effect_status"] == "POSTED"
    assert [r["reason_code"] for r in feed["discrepancies"]] == ["FEED_BEFORE_ISSUE"]
    original = inventory_state(s, store, use["issue_line_id"])
    fixed, command = s.correct(feed, body, occurred_at=at.isoformat())
    assert fixed["discrepancies"] == [] and fixed["effect_status"] == "POSTED"
    replay = post(s, f"/records/{feed['record_id']}/corrections", command, 200)
    assert replay["replayed"] is True and replay["revision_id"] == fixed["revision_id"]
    assert inventory_state(s, store, use["issue_line_id"]) == original
    detail = s.get(f"/records/{feed['record_id']}")
    assert detail["discrepancies"] and all(r["status"] == "RESOLVED" for r in detail["discrepancies"])
    s.audit.append({"feed": feed, "corrected": fixed, "inventory": original, "issue": issue})


def test_group_feed_before_issue_and_allocation_flags_once_then_resolves(scene):
    s, ids = scene
    stock, _ = s.event("STOCK", 1)
    store, issue, at, use = inventory(s, ids, group=True)
    allocated_at = datetime.now(UTC)
    allocation = post(s, "/material-allocations", {"issue_line_id": use["issue_line_id"],
        "source_binding_revision_id": issue["revision_id"], "occurred_at": allocated_at.isoformat(),
        "allocations": [{"unit_id": s.unit, "quantity_kg": "50"}]})["records"][0]
    use.update(allocation_id=allocation["record_id"], allocation_revision_id=allocation["revision_id"],
               quantity_kg="5")
    feed, body = s.event("FEED", 2, occurred_at=(at - timedelta(seconds=1)).isoformat(),
                         cycle_id=stock["cycle_id"], feeds=[use, use])
    assert feed["effect_status"] == "POSTED"
    assert sorted(r["reason_code"] for r in feed["discrepancies"]) == [
        "FEED_BEFORE_ALLOCATION", "FEED_BEFORE_ISSUE",
    ]
    original = inventory_state(s, store, use["issue_line_id"])
    intermediate, _ = s.correct(feed, body, occurred_at=at.isoformat())
    assert [r["reason_code"] for r in intermediate["discrepancies"]] == ["FEED_BEFORE_ALLOCATION"]
    current = s.get(f"/records/{feed['record_id']}")["payload"]
    fixed, _ = s.correct(feed, current, occurred_at=allocated_at.isoformat())
    assert fixed["discrepancies"] == []
    assert inventory_state(s, store, use["issue_line_id"]) == original
    s.audit.append({"feed": feed, "intermediate": intermediate, "corrected": fixed, "inventory": original})


def test_old_source_date_stays_frozen_until_feed_explicitly_selects_new_revision(scene):
    s, ids = scene
    stock, _ = s.event("STOCK", 1)
    store, issue, at, use = inventory(s, ids)
    payload = s.get(f"/records/{issue['record_id']}")["payload"]
    payload.update(client_command_id=str(uuid4()), occurred_at=(at - timedelta(seconds=3)).isoformat())
    changed = post(s, f"/records/{issue['record_id']}/corrections", {
        "expected_version": 1, "reason": "更正原领料时间，保留下游固定版本", "inventory": payload,
    }, 200)
    feed, body = s.event("FEED", 2, occurred_at=(at - timedelta(seconds=1)).isoformat(),
                         cycle_id=stock["cycle_id"], feeds=[use])
    assert [r["reason_code"] for r in feed["discrepancies"]] == ["FEED_BEFORE_ISSUE"]
    original_binding = s.get(f"/records/{feed['record_id']}")["payload"]["feeds"][0]
    assert original_binding["source_binding_revision_id"] == issue["revision_id"]
    fixed, _ = s.correct(feed, body, feeds=[{**use, "source_binding_revision_id": changed["revision_id"]}])
    assert fixed["discrepancies"] == []
    state = inventory_state(s, store, use["issue_line_id"])
    s.audit.append({"original_issue": issue, "changed_issue": changed, "feed": feed,
                    "corrected": fixed, "inventory": state})
