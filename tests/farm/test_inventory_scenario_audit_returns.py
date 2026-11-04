"""仅任务审计克隆库的新UUID公司：组分料与未分料退库不能重复占用原领料。"""

import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg.conninfo import conninfo_to_dict
from test_inventory_revision_consistency import inventory  # noqa: F401
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401


@pytest.fixture
def audited_inventory(request):
    names = ("HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE")
    if not any(os.environ.get(name) for name in names):
        pytest.skip("仅显式任务审计克隆库，不使用旧本地库")
    assert all(os.environ.get(name) for name in names), "必须同时明确两种连接文件"
    assert not os.environ.get("PGSERVICE"), "禁止环境服务配置改变连接目的"
    assert os.environ.get("PGHOSTADDR") in {None, "", "127.0.0.1"}, "禁止环境地址覆盖本机目的"
    assert not os.environ.get("PGOPTIONS"), "禁止额外数据库启动选项"
    for name in names:
        info = conninfo_to_dict(Path(os.environ[name]).read_text().strip())
        assert info["host"] == "127.0.0.1" and info["port"] == "53425"
        assert info["dbname"] == "huahai_farm_audit_20261031_f8f0bead"
        assert info.get("hostaddr") in {None, "", "127.0.0.1"}
        assert not info.get("service") and not info.get("options")
        if name.endswith("RUNTIME_DSN_FILE"):
            assert info.get("user") == "huahai_farm_runtime"
    assert os.environ.get("HUAI_FARM_REHEARSAL_PORT") == "53425"
    return request.getfixturevalue("inventory")


@pytest.mark.parametrize(
    "allocated,returned,via_allocation,expected_overdraw",
    [("80", "30", False, "110"), ("120", "0", False, "120"), ("80", "30", True, None)],
)
def test_group_return_discrepancy_counts_allocated_and_unallocated_return_once(
    audited_inventory, allocated, returned, via_allocation, expected_overdraw
):
    ids, client, base, post, _, warehouse, lots, _, _, _ = audited_inventory
    at = datetime.now(UTC).isoformat()

    def document(kind, quantity="100", **fields):
        return post(
            "/inventory/documents",
            {
                "document_type": kind,
                "occurred_at": at,
                "lines": [{"lot_id": lots[0], "quantity_kg": quantity, **fields}],
            },
        )

    document("PURCHASE", to_warehouse_id=warehouse)
    issued = document("ISSUE", from_warehouse_id=warehouse, recipient_group_id=ids["ga"])
    allocation = post(
        "/material-allocations",
        {
            "issue_line_id": issued["line_ids"][0],
            "source_binding_revision_id": issued["revision_id"],
            "occurred_at": at,
            "allocations": [{"unit_id": ids["ua"], "quantity_kg": allocated}],
        },
    )["records"][0]
    result = allocation
    if Decimal(returned):
        extra = (
            {
                "return_allocation_id": allocation["record_id"],
                "return_allocation_revision_id": allocation["revision_id"],
            }
            if via_allocation
            else {}
        )
        result = document(
            "RETURN",
            returned,
            to_warehouse_id=warehouse,
            return_issue_line_id=issued["line_ids"][0],
            return_issue_revision_id=issued["revision_id"],
            **extra,
        )
    response = client.get(
        base + "/material-destination-summary", params={"issue_line_id": issued["line_ids"][0]}
    )
    assert response.status_code == 200, response.text
    state = response.json()["data"]["items"][0]
    assert Decimal(state["unallocated_kg"]) == (
        Decimal(100) - Decimal(allocated) - (Decimal(0) if via_allocation else Decimal(returned))
    )
    conflicts = [row for row in result["discrepancies"] if row["reason_code"] == "ALLOCATION_EXCEEDS_ISSUE"]
    if expected_overdraw is None:
        assert conflicts == [], "塘退料已属于分料，不得再次占用组未分料量"
    else:
        assert len(conflicts) == 1
        assert Decimal(conflicts[0]["expected_value"]) == 100
        assert Decimal(conflicts[0]["recorded_value"]) == Decimal(expected_overdraw)
    balance = client.get(base + "/inventory/balances", params={"lot_id": lots[0]}).json()["data"]["items"]
    assert sum(Decimal(row["quantity_kg"]) for row in balance) == Decimal(returned)
    assert Decimal(state["used_kg"]) == 0


def test_purchase_transfer_allocate_feed_return_and_source_reversal_keep_separate_ledgers(audited_inventory):
    ids, client, base, post, company, warehouse, lots, _, _, _ = audited_inventory
    other = post("/units", {"group_id": ids["ga"], "name": "库存链第二塘", "unit_type": "POND"})["unit_id"]
    at = datetime.now(UTC).isoformat()
    post(
        "/production/events",
        {
            "event_type": "STOCK",
            "occurred_at": at,
            "unit_id": other,
            "species_id": ids["species"],
            "count": "10",
        },
    )

    def document(kind, quantity, **fields):
        return post(
            "/inventory/documents",
            {
                "document_type": kind,
                "occurred_at": at,
                "lines": [{"lot_id": lots[0], "quantity_kg": quantity, **fields}],
            },
        )

    def balances():
        result = client.get(base + "/inventory/balances", params={"lot_id": lots[0]})
        assert result.status_code == 200, result.text
        return {row["warehouse_id"]: Decimal(row["quantity_kg"]) for row in result.json()["data"]["items"]}

    def summary():
        result = client.get(
            base + "/material-destination-summary", params={"issue_line_id": issued["line_ids"][0]}
        )
        assert result.status_code == 200, result.text
        return result.json()["data"]["items"][0]

    document("PURCHASE", "1000", to_warehouse_id=company)
    document("TRANSFER", "400", from_warehouse_id=company, to_warehouse_id=warehouse)
    issued = document("ISSUE", "100", from_warehouse_id=warehouse, recipient_group_id=ids["ga"])
    allocated = post(
        "/material-allocations",
        {
            "issue_line_id": issued["line_ids"][0],
            "source_binding_revision_id": issued["revision_id"],
            "occurred_at": at,
            "allocations": [
                {"unit_id": ids["ua"], "quantity_kg": "40"},
                {"unit_id": other, "quantity_kg": "60"},
            ],
        },
    )["records"]
    assert balances() == {company: Decimal(600), warehouse: Decimal(300)}

    def feed(unit, allocation, quantity):
        return post(
            "/production/events",
            {
                "event_type": "FEED",
                "occurred_at": at,
                "unit_id": unit,
                "feeds": [
                    {
                        "issue_line_id": issued["line_ids"][0],
                        "source_binding_revision_id": issued["revision_id"],
                        "allocation_id": allocation["record_id"],
                        "allocation_revision_id": allocation["revision_id"],
                        "lot_id": lots[0],
                        "quantity_kg": quantity,
                    }
                ],
            },
        )

    feed(ids["ua"], allocated[0], "20")
    feed(ids["ua"], allocated[0], "10")
    feed(other, allocated[1], "50")
    assert balances() == {company: Decimal(600), warehouse: Decimal(300)}, "投喂不能再次扣仓"
    document(
        "RETURN",
        "5",
        to_warehouse_id=warehouse,
        return_issue_line_id=issued["line_ids"][0],
        return_issue_revision_id=issued["revision_id"],
        return_allocation_id=allocated[0]["record_id"],
        return_allocation_revision_id=allocated[0]["revision_id"],
    )
    assert balances() == {company: Decimal(600), warehouse: Decimal(305)}
    state = summary()
    assert [
        Decimal(state[key])
        for key in ("issued_kg", "allocated_kg", "used_kg", "returned_kg", "unused_kg", "unallocated_kg")
    ] == [100, 100, 80, 5, 15, 0]
    units = {row["unit_id"]: row for row in state["units"]}
    assert Decimal(units[ids["ua"]]["unused_kg"]) == 5 and Decimal(units[other]["unused_kg"]) == 10
    daily_result = client.get(base + "/units/" + ids["ua"] + "/daily-totals")
    assert daily_result.status_code == 200, daily_result.text
    daily = daily_result.json()["data"]["items"]
    feed_day = [row for row in daily if row["event_type"] == "FEED"]
    assert len(feed_day) == 1 and feed_day[0]["event_count"] == 2 and Decimal(feed_day[0]["feed_kg"]) == 30

    detail = client.get(base + "/records/" + issued["record_id"]).json()["data"]
    original = detail["payload"]
    original["lines"][0]["quantity_kg"] = "90"
    original["client_command_id"] = str(uuid4())
    corrected = post(
        "/records/" + issued["record_id"] + "/corrections",
        {"expected_version": 1, "reason": "原领料实际为90公斤", "inventory": original},
        200,
    )
    assert balances() == {company: Decimal(600), warehouse: Decimal(315)}
    assert not summary()["source_binding_changed"], "数量更正不更换冻结的原来源身份"
    assert any(row["reason_code"] == "ALLOCATION_EXCEEDS_ISSUE" for row in corrected["discrepancies"])
    feed(ids["ua"], allocated[0], "2")
    assert balances() == {company: Decimal(600), warehouse: Decimal(315)}
    voided = post(
        "/records/" + issued["record_id"] + "/voids",
        {"expected_version": 2, "reason": "原领料整单撤销，保留后续现场事实"},
        200,
    )
    assert balances() == {company: Decimal(600), warehouse: Decimal(405)}
    state = summary()
    assert state["source_binding_changed"] and Decimal(state["issued_kg"]) == 0
    assert Decimal(state["used_kg"]) == 82 and Decimal(state["returned_kg"]) == 5
    assert any(row["reason_code"] == "MATERIAL_USE_EXCEEDS_ISSUE" for row in voided["discrepancies"])
    offline_issue = document("ISSUE", "500", from_warehouse_id=warehouse, recipient_unit_id=ids["ua"])
    assert balances() == {company: Decimal(600), warehouse: Decimal(-95)}
    assert any(
        row["reason_code"] == "WAREHOUSE_BALANCE_NEGATIVE" and Decimal(row["recorded_value"]) == -95
        for row in offline_issue["discrepancies"]
    )


def test_reference_formula_day_one_and_manual_correction_do_not_change_actual_feed(audited_inventory):
    ids, client, base, post, _, warehouse, lots, _, _, _ = audited_inventory
    unit = post("/units", {"group_id": ids["ga"], "name": "参考公式塘", "unit_type": "POND"})["unit_id"]
    template = post(
        "/templates", {"name": "库存链参考公式", "category": "AQUACULTURE", "species_id": ids["species"]}
    )["template_id"]
    version = post(
        f"/templates/{template}/versions",
        {
            "expected_version": 0,
            "fields": [
                {"key": "rate", "label": "参考系数", "value_type": "NUMBER", "unit": "kg"},
                {
                    "key": "suggested",
                    "label": "参考投喂",
                    "value_type": "NUMBER",
                    "unit": "kg",
                    "compute": {
                        "scope": "SOURCE_INTAKE",
                        "expression": "age*rate",
                        "precision": 3,
                        "inputs": [
                            {"name": "age", "source": "SOURCE_AGE_DAYS"},
                            {"name": "rate", "source": "EXTRA_VALUE", "field_key": "rate"},
                        ],
                    },
                },
            ],
        },
    )["version"]
    at = datetime.now(UTC).isoformat()
    stocked = post(
        "/production/events",
        {
            "event_type": "STOCK",
            "unit_id": unit,
            "occurred_at": at,
            "species_id": ids["species"],
            "count": "10",
        },
    )

    def document(kind, **fields):
        return post(
            "/inventory/documents",
            {
                "document_type": kind,
                "occurred_at": at,
                "lines": [{"lot_id": lots[0], "quantity_kg": "100", **fields}],
            },
        )

    document("PURCHASE", to_warehouse_id=warehouse)
    issued = document("ISSUE", from_warehouse_id=warehouse, recipient_unit_id=unit)
    sources = client.get(base + f"/units/{unit}/source-intakes", params={"occurred_at": at})
    assert sources.status_code == 200, sources.text
    intake = sources.json()["data"]["source_intakes"][0]
    assert intake["age_days"] == 1
    fed = post(
        "/production/events",
        {
            "event_type": "FEED",
            "unit_id": unit,
            "occurred_at": at,
            "template_ref": {"template_id": template, "version": version},
            "extra_values": {"rate": "2"},
            "calculation_corrections": [
                {
                    "field_key": "suggested",
                    "intake_id": intake["intake_id"],
                    "corrected_value": "20",
                    "reason": "现场调整参考值",
                }
            ],
            "feeds": [
                {
                    "issue_line_id": issued["line_ids"][0],
                    "source_binding_revision_id": issued["revision_id"],
                    "lot_id": lots[0],
                    "quantity_kg": "7",
                }
            ],
        },
    )
    assert fed["reference_only"]
    snapshot = fed["calculation_snapshots"][0]
    assert snapshot["calculated_value"] == "2.000" and snapshot["corrected_value"] == "20.000"
    assert snapshot["correction_reason"] == "现场调整参考值" and snapshot["effective_value"] == "20.000"
    state = client.get(
        base + "/material-destination-summary", params={"issue_line_id": issued["line_ids"][0]}
    ).json()["data"]["items"][0]
    assert Decimal(state["used_kg"]) == 7 and Decimal(state["unused_kg"]) == 93
    balance = client.get(base + "/inventory/balances", params={"lot_id": lots[0]}).json()["data"]["items"]
    assert sum(Decimal(row["quantity_kg"]) for row in balance) == 0
    workspace = client.get(base + f"/units/{unit}/workspace").json()["data"]
    assert workspace["current_cycle"]["cycle_id"] == stocked["cycle_id"]
    assert Decimal(workspace["quantity"]["count"]) == 10
    feed_day = next(row for row in workspace["daily_totals"] if row["event_type"] == "FEED")
    assert Decimal(feed_day["feed_kg"]) == 7
