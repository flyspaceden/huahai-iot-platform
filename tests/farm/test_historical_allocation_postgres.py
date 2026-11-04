"""仅显式临时审计克隆库：换组后的补记、必要来源、原回执及当前塘权限。"""

import os
from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401

from huahai_iot_farm.permissions import PERMISSION_CODES
from huahai_iot_farm.repository import PostgresFarmRepository
from huahai_iot_farm.structure_move import UnitGroupMove, move


@pytest.fixture
def allocated_scene(request):
    if not all(
        os.environ.get(k)
        for k in ("HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE")
    ):
        pytest.skip("仅使用显式指定的独立克隆库")
    ids, owner_file, connect, clients, base, post, _ = request.getfixturevalue("isolated_scene")
    repo = PostgresFarmRepository(connect)
    second = post("/groups", {"station_id": ids["a"], "name": "当前二组"})["group_id"]
    warehouse = post(
        "/warehouses", {"name": "历史分料基地仓", "warehouse_type": "BASE", "station_id": ids["a"]}
    )["warehouse_id"]
    product = post("/feed-products", {"name": "历史分料饲料", "brand": "测试"})["product_id"]
    lot = post("/feed-lots", {"product_id": product, "lot_number": str(uuid4())})["lot_id"]
    before = datetime.now(UTC)

    def document(kind, **fields):
        return post(
            "/inventory/documents",
            {
                "document_type": kind,
                "occurred_at": before.isoformat(),
                "lines": [{"lot_id": lot, "quantity_kg": "100", **fields}],
            },
        )

    document("PURCHASE", to_warehouse_id=warehouse)
    issued = document("ISSUE", from_warehouse_id=warehouse, recipient_group_id=ids["ga"])
    with psycopg.connect(owner_file.read_text().strip()) as c:
        for actor in ("user", "peer"):
            member = c.execute(
                "SELECT membership_id FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
                (ids["org"], ids[actor]),
            ).fetchone()[0]
            codes = ["structure.unit.move_group"] if actor == "user" else PERMISSION_CODES
            for code in codes:
                c.execute(
                    "INSERT INTO farm.member_permission_overrides "
                    "(organization_id,membership_id,permission_code,allowed,updated_by) "
                    "VALUES(%s,%s,%s,%s,%s) "
                    "ON CONFLICT(membership_id,permission_code) DO UPDATE SET allowed=excluded.allowed",
                    (ids["org"], member, code, actor == "user" or code == "allocations.create", ids["user"]),
                )
            if actor == "peer":
                c.execute(
                    "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
                    "VALUES(%s,%s,%s,%s)",
                    (ids["org"], member, ids["ua"], ids["user"]),
                )
    unit = repo.run(ids["user"], ids["org"], lambda tx: tx.resource("unit", ids["ua"]))
    repo.run(
        ids["user"],
        ids["org"],
        lambda tx: move(
            tx,
            ids["ua"],
            UnitGroupMove(
                client_command_id=uuid4(),
                expected_version=unit["version"],
                group_id=second,
                reason="实际换组",
            ),
        ),
    )
    body = {
        "client_command_id": str(uuid4()),
        "issue_line_id": issued["line_ids"][0],
        "source_binding_revision_id": issued["revision_id"],
        "occurred_at": before.isoformat(),
        "allocations": [{"unit_id": ids["ua"], "quantity_kg": "5"}],
    }
    return ids, owner_file, clients[1], base, body


def test_late_allocation_uses_occurrence_group_and_current_pond_acl_including_recovery(allocated_scene):
    ids, owner_file, client, base, body = allocated_scene
    source = client.get(
        base + "/inventory/operation-options", params={"operation": "ALLOCATE", "kind": "sources"}
    )
    assert source.status_code == 200, source.text
    rows = source.json()["data"]["items"]
    assert any(row["issue_line_id"] == body["issue_line_id"] for row in rows), (
        "当前A塘权限必须能选历史组的必要领料来源"
    )
    assert all(row["recipient_group_id"] == ids["ga"] for row in rows)
    assert all(row["from_warehouse_id"] is None and row["from_warehouse_name"] is None for row in rows)
    units = client.get(
        base + "/inventory/operation-options", params={"operation": "ALLOCATE", "kind": "units"}
    )
    assert units.status_code == 200, units.text
    assert {row["unit_id"] for row in units.json()["data"]["items"]} == {ids["ua"]}
    assert client.get(base + "/warehouses").status_code == 403
    with psycopg.connect(owner_file.read_text().strip()) as c:
        count = c.execute(
            "SELECT count(*) FROM farm.inventory_ledger WHERE organization_id=%s", (ids["org"],)
        ).fetchone()[0]
    result = client.post(base + "/material-allocations", json=body)
    assert result.status_code == 201, result.text
    record = result.json()["data"]["records"][0]
    retry = client.post(base + "/material-allocations", json=body)
    assert retry.status_code == 201, retry.text
    assert retry.json()["data"]["replayed"] is True
    receipt = client.get(base + "/sync/receipts/" + body["client_command_id"])
    assert receipt.status_code == 200, receipt.text
    assert receipt.json()["data"]["records"][0]["record_id"] == record["record_id"]
    with psycopg.connect(owner_file.read_text().strip()) as c:
        saved = c.execute(
            "SELECT from_group_id,to_unit_id FROM farm.material_allocations WHERE revision_id=%s",
            (record["revision_id"],),
        ).fetchone()
        assert tuple(map(str, saved)) == (ids["ga"], ids["ua"])
        assert (
            c.execute(
                "SELECT count(*) FROM farm.inventory_ledger WHERE organization_id=%s", (ids["org"],)
            ).fetchone()[0]
            == count
        )
    now = deepcopy(body)
    now.update(client_command_id=str(uuid4()), occurred_at=datetime.now(UTC).isoformat())
    rejected = client.post(base + "/material-allocations", json=now)
    assert rejected.status_code == 422, rejected.text
    unknown = deepcopy(body)
    unknown.update(client_command_id=str(uuid4()), occurred_at="2025-01-01T00:00:00+08:00")
    assert client.post(base + "/material-allocations", json=unknown).status_code == 422
    other = deepcopy(body)
    other.update(client_command_id=str(uuid4()))
    other["allocations"][0]["unit_id"] = ids["ub"]
    assert client.post(base + "/material-allocations", json=other).status_code == 404

    with psycopg.connect(owner_file.read_text().strip()) as c:
        c.execute(
            "UPDATE farm.member_permission_overrides SET allowed=true WHERE organization_id=%s "
            "AND permission_code IN ('records.void','inventory.return') AND membership_id IN "
            "(SELECT membership_id FROM farm.company_memberships WHERE user_id=%s AND organization_id=%s)",
            (ids["org"], ids["peer"], ids["org"]),
        )
    voided = client.post(
        base + "/records/" + record["record_id"] + "/voids",
        json={
            "client_command_id": str(uuid4()),
            "expected_version": 1,
            "reason": "原分料数量错记，保留历史撤销",
        },
    )
    assert voided.status_code == 200, voided.text
    with psycopg.connect(owner_file.read_text().strip()) as c:
        assert (
            c.execute(
                "SELECT count(*) FROM farm.inventory_ledger WHERE organization_id=%s", (ids["org"],)
            ).fetchone()[0]
            == count
        )

    option = client.get(
        base + "/inventory/operation-options", params={"operation": "RETURN", "kind": "units"}
    )
    assert option.status_code == 200, option.text
    assert {row["unit_id"] for row in option.json()["data"]["items"]} == {ids["ua"]}
    option = client.get(
        base + "/inventory/operation-options", params={"operation": "RETURN", "kind": "groups"}
    )
    assert option.status_code == 200, option.text
    assert ids["ga"] not in {row["group_id"] for row in option.json()["data"]["items"]}
    assert client.get(base + "/material-issues").status_code == 403
