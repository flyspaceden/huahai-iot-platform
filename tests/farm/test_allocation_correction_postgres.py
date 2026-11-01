"""仅显式53425任务审计库的新UUID公司；默认跳过，不读取旧本地库。"""

from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from test_inventory_scenario_audit_returns import (  # noqa: F401 -- pytest依赖链。
    audited_inventory,
    inventory,
    isolated_scene,
)

from huahai_iot_farm.permissions import PERMISSION_CODES


@pytest.fixture
def allocation_scene(audited_inventory, request):  # noqa: F811 -- pytest注入导入的fixture。
    ids, client, base, post, _, warehouse, lots, _, _, _ = audited_inventory
    _, owner_file, _, clients, _, _, _ = request.getfixturevalue("isolated_scene")
    target = post("/units", {"name": "分料更正乙塘", "unit_type": "POND", "group_id": ids["ga"]})["unit_id"]
    at = datetime.now(UTC).isoformat()
    post(
        "/production/events",
        {
            "event_type": "STOCK",
            "occurred_at": at,
            "unit_id": target,
            "species_id": ids["species"],
            "count": "10",
        },
    )

    def document(kind, quantity="100", lot=None, **directions):
        return post(
            "/inventory/documents",
            {
                "document_type": kind,
                "occurred_at": at,
                "lines": [{"lot_id": lot or lots[0], "quantity_kg": quantity, **directions}],
            },
        )

    document("PURCHASE", "500", to_warehouse_id=warehouse)
    issue = document("ISSUE", from_warehouse_id=warehouse, recipient_group_id=ids["ga"])
    allocation = post(
        "/material-allocations",
        {
            "occurred_at": at,
            "note": "甲塘原分料",
            "issue_line_id": issue["line_ids"][0],
            "source_binding_revision_id": issue["revision_id"],
            "allocations": [{"unit_id": ids["ua"], "quantity_kg": "30"}],
        },
    )["records"][0]
    feed = post(
        "/production/events",
        {
            "event_type": "FEED",
            "unit_id": ids["ua"],
            "occurred_at": at,
            "feeds": [
                {
                    "issue_line_id": issue["line_ids"][0],
                    "source_binding_revision_id": issue["revision_id"],
                    "allocation_id": allocation["record_id"],
                    "allocation_revision_id": allocation["revision_id"],
                    "lot_id": lots[0],
                    "quantity_kg": "10",
                }
            ],
        },
    )
    returned = document(
        "RETURN",
        "5",
        to_warehouse_id=warehouse,
        return_issue_line_id=issue["line_ids"][0],
        return_issue_revision_id=issue["revision_id"],
        return_allocation_id=allocation["record_id"],
        return_allocation_revision_id=allocation["revision_id"],
    )

    def detail(record):
        response = client.get(base + "/records/" + record["record_id"])
        assert response.status_code == 200, response.text
        return response.json()["data"]

    def correct(**changes):
        current = detail(allocation)
        body = deepcopy(current["payload"])
        for key in ("unit_id", "quantity_kg"):
            if key in changes:
                body["allocations"][0][key] = changes.pop(key)
        body.update(changes)
        command = {
            "client_command_id": str(uuid4()),
            "expected_version": current["revision"],
            "reason": "现场核对分料",
            "allocation": body,
        }
        result = client.post(base + "/records/" + allocation["record_id"] + "/corrections", json=command)
        assert result.status_code == 200, result.text
        return result.json()["data"], command

    def summary(issue_line=None):
        response = client.get(
            base + "/material-destination-summary",
            params={"issue_line_id": issue_line or issue["line_ids"][0]},
        )
        assert response.status_code == 200, response.text
        return response.json()["data"]["items"][0]

    def ledger():
        with psycopg.connect(owner_file.read_text().strip(), hostaddr="127.0.0.1") as c:
            return c.execute(
                "SELECT count(*),sum(quantity_delta_kg) FROM farm.inventory_ledger WHERE organization_id=%s",
                (ids["org"],),
            ).fetchone()

    return SimpleNamespace(**locals())


def test_quantity_correction_preserves_frozen_uses_receipt_and_old_version(allocation_scene):
    s = allocation_scene
    before = s.ledger()
    old_feed, old_return = s.detail(s.feed), s.detail(s.returned)
    revised, command = s.correct(quantity_kg="20", note="实际分料20公斤")
    assert revised["record_id"] == s.allocation["record_id"] and revised["revision"] == 2
    assert s.ledger() == before
    state = s.summary()
    unit = next(row for row in state["units"] if row["unit_id"] == s.ids["ua"])
    assert Decimal(unit["received_kg"]) == 20 and Decimal(unit["unused_kg"]) == 5
    assert s.detail(s.feed)["payload"]["feeds"] == old_feed["payload"]["feeds"]
    assert s.detail(s.feed)["current_revision"]["revision_id"] == old_feed["current_revision"]["revision_id"]
    assert s.detail(s.returned)["payload"]["lines"] == old_return["payload"]["lines"]
    assert (
        s.detail(s.returned)["current_revision"]["revision_id"]
        == old_return["current_revision"]["revision_id"]
    )
    repeated = s.client.post(s.base + "/records/" + s.allocation["record_id"] + "/corrections", json=command)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["data"]["replayed"] is True
    assert s.detail(s.allocation)["revision"] == 2
    stale = {**command, "client_command_id": str(uuid4())}
    assert (
        s.client.post(
            s.base + "/records/" + s.allocation["record_id"] + "/corrections", json=stale
        ).status_code
        == 409
    )
    with psycopg.connect(s.owner_file.read_text().strip(), hostaddr="127.0.0.1") as c:
        rows = c.execute(
            "SELECT a.revision_id,a.quantity_kg,r.operation,r.review_requirement "
            "FROM farm.material_allocations a JOIN farm.record_revisions r USING(revision_id) "
            "WHERE a.organization_id=%s AND a.allocation_id=%s ORDER BY r.revision_no",
            (s.ids["org"], s.allocation["record_id"]),
        ).fetchall()
    assert len(rows) == 2 and str(rows[0][0]) == s.allocation["revision_id"]
    assert rows[0][1] == 30 and rows[1][1] == 20 and rows[1][2] == "CORRECT"
    assert rows[1][3] in {"REQUIRED", "EXEMPT"}


def test_target_correction_keeps_old_pond_use_and_return_and_no_extra_stock_debit(allocation_scene):
    s = allocation_scene
    before = s.ledger()
    result, _ = s.correct(unit_id=s.target)
    assert s.ledger() == before
    units = {row["unit_id"]: row for row in s.summary()["units"]}
    assert Decimal(units[s.ids["ua"]]["used_kg"]) == 10
    assert Decimal(units[s.ids["ua"]]["returned_kg"]) == 5
    assert Decimal(units[s.ids["ua"]]["unused_kg"]) == -15
    assert Decimal(units[s.target]["received_kg"]) == 30
    assert Decimal(units[s.target]["returned_kg"]) == 0
    assert Decimal(units[s.target]["unused_kg"]) == 30
    assert any(
        row["reason_code"] == "MATERIAL_USE_EXCEEDS_ALLOCATION" and row["resource_id"] == s.ids["ua"]
        for row in result["discrepancies"]
    )


def test_old_issue_lot_change_does_not_silently_rebind_corrected_allocation(allocation_scene):
    s = allocation_scene
    old = s.detail(s.issue)["payload"]
    old["lines"][0]["lot_id"] = s.lots[1]
    s.post(
        "/records/" + s.issue["record_id"] + "/corrections",
        {"expected_version": 1, "reason": "领料批号核对", "inventory": old},
        200,
    )
    before = s.ledger()
    revised, _ = s.correct(quantity_kg="25")
    assert s.ledger() == before
    current = s.detail(s.allocation)
    assert current["allocation"]["source_binding_revision_id"] == s.issue["revision_id"]
    assert current["allocation"]["lot_id"] == s.lots[0]
    assert any(row["reason_code"] == "SOURCE_BINDING_CHANGED" for row in revised["discrepancies"])
    assert s.detail(s.feed)["payload"]["feeds"][0]["lot_id"] == s.lots[0]


def test_source_change_rechecks_all_prior_issues_again_on_later_correction_and_void(allocation_scene):
    s = allocation_scene
    newer = s.document("ISSUE", lot=s.lots[1], from_warehouse_id=s.warehouse, recipient_group_id=s.ids["ga"])
    s.correct(
        issue_line_id=newer["line_ids"][0], source_binding_revision_id=newer["revision_id"], unit_id=s.target
    )
    last, _ = s.correct(quantity_kg="25")
    assert any(
        row["reason_code"] == "MATERIAL_USE_EXCEEDS_ALLOCATION" and row["resource_id"] == s.ids["ua"]
        for row in last["discrepancies"]
    )
    old_units = {row["unit_id"]: row for row in s.summary()["units"]}
    assert Decimal(old_units[s.ids["ua"]]["unused_kg"]) == -15
    assert Decimal(s.summary(newer["line_ids"][0])["allocated_kg"]) == 25
    before = s.ledger()
    s.post(
        "/records/" + s.allocation["record_id"] + "/voids",
        {"expected_version": 3, "reason": "整笔分料撤销"},
        200,
    )
    assert s.ledger() == before
    assert Decimal(s.summary(newer["line_ids"][0])["allocated_kg"]) == 0
    assert Decimal(s.summary()["returned_kg"]) == 5 and Decimal(s.summary()["used_kg"]) == 10


def test_complete_record_requires_both_history_ponds_but_feeding_option_is_current_only(allocation_scene):
    s = allocation_scene
    s.correct(unit_id=s.target)
    peer = s.clients[1]
    with psycopg.connect(s.owner_file.read_text().strip(), hostaddr="127.0.0.1") as c:
        member = c.execute(
            "SELECT membership_id FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
            (s.ids["org"], s.ids["peer"]),
        ).fetchone()[0]
        for code in PERMISSION_CODES:
            c.execute(
                "INSERT INTO farm.member_permission_overrides "
                "(organization_id,membership_id,permission_code,allowed,updated_by) VALUES(%s,%s,%s,%s,%s) "
                "ON CONFLICT(membership_id,permission_code) DO UPDATE SET allowed=excluded.allowed",
                (s.ids["org"], member, code, code in {"inventory.read", "production.feed"}, s.ids["user"]),
            )
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "VALUES(%s,%s,%s,%s)",
            (s.ids["org"], member, s.target, s.ids["user"]),
        )
    denied = peer.get(s.base + "/records/" + s.allocation["record_id"])
    assert denied.status_code in {403, 404}, denied.text
    options = peer.get(s.base + "/production/feed-sources", params={"unit_id": s.target})
    assert options.status_code == 200, options.text
    sources = options.json()["data"]["items"]
    selected = [row for row in sources if row.get("allocation_id") == s.allocation["record_id"]]
    assert len(selected) == 1 and options.json()["data"]["unit_id"] == s.target
    assert selected[0]["allocation_revision_id"] == s.detail(s.allocation)["current_revision"]["revision_id"]


def test_two_old_sources_write_distinct_differences_on_same_correction_revision(allocation_scene):
    s = allocation_scene
    second = s.document("ISSUE", lot=s.lots[1], from_warehouse_id=s.warehouse, recipient_group_id=s.ids["ga"])
    version2, _ = s.correct(
        issue_line_id=second["line_ids"][0], source_binding_revision_id=second["revision_id"], quantity_kg="5"
    )
    s.post(
        "/production/events",
        {
            "event_type": "FEED",
            "unit_id": s.ids["ua"],
            "occurred_at": s.at,
            "feeds": [
                {
                    "issue_line_id": second["line_ids"][0],
                    "source_binding_revision_id": second["revision_id"],
                    "allocation_id": s.allocation["record_id"],
                    "allocation_revision_id": version2["revision_id"],
                    "lot_id": s.lots[1],
                    "quantity_kg": "10",
                }
            ],
        },
    )
    third = s.document("ISSUE", from_warehouse_id=s.warehouse, recipient_group_id=s.ids["ga"])
    version3, _ = s.correct(
        issue_line_id=third["line_ids"][0], source_binding_revision_id=third["revision_id"], quantity_kg="1"
    )
    differences = [
        row
        for row in version3["discrepancies"]
        if row["reason_code"] == "MATERIAL_USE_EXCEEDS_ALLOCATION" and row["resource_id"] == s.ids["ua"]
    ]
    assert len(differences) == 2
    assert sorted(Decimal(row["recorded_value"]) for row in differences) == [Decimal(10), Decimal(15)]
    assert len({row["discrepancy_id"] for row in differences}) == 2
    with psycopg.connect(s.owner_file.read_text().strip(), hostaddr="127.0.0.1") as c:
        durable = c.execute(
            "SELECT discrepancy_id,recorded_value FROM farm.record_discrepancies "
            "WHERE organization_id=%s AND revision_id=%s AND resource_id=%s "
            "AND reason_code='MATERIAL_USE_EXCEEDS_ALLOCATION' AND status='OPEN'",
            (s.ids["org"], version3["revision_id"], s.ids["ua"]),
        ).fetchall()
    assert len(durable) == 2 and sorted(row[1] for row in durable) == [Decimal(10), Decimal(15)]


def test_correction_uses_actual_occurrence_group_after_pond_has_changed_group(allocation_scene):
    s = allocation_scene
    group = s.post("/groups", {"station_id": s.ids["a"], "name": "分料更正第二管理组"})["group_id"]
    with psycopg.connect(s.owner_file.read_text().strip(), hostaddr="127.0.0.1") as c:
        version = c.execute(
            "SELECT version FROM farm.production_units WHERE organization_id=%s AND unit_id=%s",
            (s.ids["org"], s.ids["ua"]),
        ).fetchone()[0]
    s.post(
        "/units/" + s.ids["ua"] + "/group-moves",
        {"expected_version": version, "group_id": group, "reason": "塘口实际换组"},
    )
    original, _ = s.correct(note="保留换组前分料实际时间")
    assert original["revision"] == 2
    current = s.detail(s.allocation)
    assert current["allocation"]["from_group_id"] == s.ids["ga"]
    body = deepcopy(current["payload"])
    body["occurred_at"] = datetime.now(UTC).isoformat()
    response = s.client.post(
        s.base + "/records/" + s.allocation["record_id"] + "/corrections",
        json={
            "client_command_id": str(uuid4()),
            "expected_version": 2,
            "reason": "错误改为换组后日期",
            "allocation": body,
        },
    )
    assert response.status_code == 422, response.text
    assert s.detail(s.allocation)["revision"] == 2
