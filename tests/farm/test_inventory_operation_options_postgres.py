"""独立合成公司中的库存必要选项及本人回执，须显式启用同一PG专库守卫。"""

import json
from pathlib import Path
from uuid import uuid4

import pytest
import test_operational_permissions_postgres as prepared
from fastapi.testclient import TestClient
from test_operational_permissions_postgres import (
    cmd,
    data,
    database_counts,
)
from test_operational_permissions_postgres import (
    operation_scene as prepared_scene,  # noqa: F401 -- pytest fixture，重定向全部本轮材料。
)

from huahai_iot_farm import create_farm_app, warehouse
from huahai_iot_farm.permissions import baseline
from huahai_iot_farm.repository import FarmError, PostgresFarmRepository

ARTIFACTS = Path(__file__).resolve().parents[2] / ".local/inventory-operation-20261025"
KINDS = {
    "PURCHASE": {"warehouses", "lots", "products", "stations"},
    "TRANSFER": {"warehouses", "lots"},
    "ISSUE": {"warehouses", "lots", "groups", "units"},
    "RETURN": {"warehouses", "sources", "units", "groups"},
    "ALLOCATE": {"sources", "units"},
}
FIELDS = {
    "warehouses": {
        "warehouse_id",
        "name",
        "warehouse_type",
        "station_id",
        "station_name",
        "business_timezone",
    },
    "groups": {"group_id", "name", "station_id", "station_name", "business_timezone"},
    "units": {
        "unit_id",
        "name",
        "unit_type",
        "group_id",
        "group_name",
        "station_id",
        "station_name",
        "business_timezone",
    },
    "stations": {"station_id", "name", "business_timezone"},
    "products": {"product_id", "name", "brand"},
    "lots": {"lot_id", "lot_number", "product_id", "feed_name", "brand"},
    "sources": {
        "source_kind",
        "source_id",
        "issue_line_id",
        "source_binding_revision_id",
        "allocation_id",
        "allocation_revision_id",
        "lot_id",
        "feed_name",
        "brand",
        "lot_number",
        "source_quantity_kg",
        "occurred_at",
        "recipient_unit_id",
        "recipient_unit_name",
        "recipient_group_id",
        "recipient_group_name",
        "station_id",
        "station_name",
        "business_timezone",
        "from_warehouse_id",
        "from_warehouse_name",
    },
}


@pytest.fixture(scope="module")
def inventory_scene(request, tmp_path_factory):
    # 复用严格PG守卫与正常HTTP建账，所有材料定向本轮目录，不触及main16。
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(prepared, "ARTIFACTS", ARTIFACTS)
        s = request.getfixturevalue("prepared_scene")
        company = next(
            row
            for row in data(s.clients["owner"].get(s.base + "/warehouses"))["items"]
            if row["warehouse_type"] == "COMPANY"
        )["warehouse_id"]
        actors = {
            "purchase": "inventory.purchase",
            "transfer": "inventory.transfer",
            "issue": "inventory.issue",
            "return_unit": "inventory.return",
            "return_group": "inventory.return",
            "allocate": "allocations.create",
            "read_only": "inventory.read",
        }
        actor_ids, memberships = {}, {}
        display_names = {
            "purchase": "仅采购人员",
            "transfer": "仅调拨人员",
            "issue": "仅领料人员",
            "return_unit": "仅退料人员（塘）",
            "return_group": "仅退料人员（组）",
            "allocate": "仅分料人员",
            "read_only": "库存查看人员",
        }
        with s.owner() as connection:
            for actor, code in actors.items():
                identity = str(uuid4())
                actor_ids[actor] = identity
                connection.execute(
                    "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,%s)",
                    (identity, display_names[actor]),
                )
                member = connection.execute(
                    "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
                    "VALUES(%s,%s,'FARMER','SCOPED') RETURNING membership_id",
                    (s.ids["org"], identity),
                ).fetchone()[0]
                memberships[actor] = member
                for permission in baseline("FARMER") | {code}:
                    connection.execute(
                        "INSERT INTO farm.member_permission_overrides"
                        "(organization_id,membership_id,permission_code,allowed,updated_by) "
                        "VALUES(%s,%s,%s,%s,%s)",
                        (s.ids["org"], member, permission, permission == code, s.ids["owner"]),
                    )
                scopes = [("warehouse", s.warehouse)] if actor != "allocate" else []
                if actor in {"purchase", "transfer"}:
                    scopes.append(("warehouse", company))
                if actor == "purchase":
                    scopes.append(("station", s.ids["station"]))
                if actor in {"issue", "return_group", "allocate"}:
                    scopes.append(("group", s.ids["group"]))
                if actor in {"return_unit", "read_only"}:
                    scopes.append(("unit", s.ids["a"]))
                for kind, resource in scopes:
                    connection.execute(
                        f"INSERT INTO farm.member_scopes(organization_id,membership_id,{kind}_id,granted_by) "
                        "VALUES(%s,%s,%s,%s)",
                        (s.ids["org"], member, resource, s.ids["owner"]),
                    )
        app = create_farm_app(
            s.runtime,
            local_test_mode=True,
            local_profiles=actor_ids,
            load_alert_provider_from_environment=False,
            private_storage_root=tmp_path_factory.mktemp("inventory-private"),
        )
        clients = {}
        for actor in actors:
            client = TestClient(app)
            login = data(client.post(prepared.PREFIX + "/auth/local-session", json={"profile": actor}))
            client.headers["Authorization"] = "Bearer " + login["access_token"]
            context = data(
                client.post(prepared.PREFIX + "/auth/company-context", json={"organization_id": s.ids["org"]})
            )
            client.headers["Authorization"] = "Bearer " + context["access_token"]
            clients[actor] = client
        product = s.post(
            "/feed-products", cmd(name="另一种合成饲料", brand="本地品牌", specification="非必要规格")
        )["product_id"]
        second_lot = s.post(
            "/feed-lots", cmd(product_id=product, lot_number="第二合成批号", supplier_name="不得返回的供应商")
        )["lot_id"]
        s.inventory_clients, s.inventory_actors, s.inventory_memberships = clients, actors, memberships
        s.company_warehouse, s.second_lot = company, second_lot
        yield s
        for client in clients.values():
            client.close()
        manifest = json.loads((ARTIFACTS / "manifest.json").read_text())
        manifest["inventory_profiles"] = actor_ids
        manifest["inventory_profile_names"] = display_names
        manifest["inventory_memberships"] = {key: str(value) for key, value in memberships.items()}
        (ARTIFACTS / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
        (ARTIFACTS / "manifest.json").chmod(0o600)


def read_options(s, actor, operation, kind, **params):
    return s.inventory_clients[actor].get(
        s.base + "/inventory/operation-options", params={"operation": operation, "kind": kind, **params}
    )


def send(s, actor, path, body):
    return data(s.inventory_clients[actor].post(s.base + path, json=body), 201)


def inventory_body(s, operation, quantity="1", allocated=False, group=False):
    line = {"lot_id": s.lot, "quantity_kg": quantity}
    if operation == "PURCHASE":
        line["to_warehouse_id"] = s.company_warehouse
    elif operation == "TRANSFER":
        line.update(from_warehouse_id=s.company_warehouse, to_warehouse_id=s.warehouse)
    elif operation == "ISSUE":
        line.update(from_warehouse_id=s.warehouse, recipient_unit_id=s.ids["a"])
    else:
        issue = s.group_issue if allocated or group else s.direct
        line.update(
            to_warehouse_id=s.warehouse,
            return_issue_line_id=issue["line_ids"][0],
            return_issue_revision_id=issue["revision_id"],
        )
        if allocated:
            allocation = s.allocations["records"][0]
            line.update(
                return_allocation_id=allocation["record_id"],
                return_allocation_revision_id=allocation["revision_id"],
            )
    return cmd(document_type=operation, occurred_at=prepared.WHEN, lines=[line], note="库存单动作演练")


def allocate_body(s):
    return cmd(
        issue_line_id=s.group_issue["line_ids"][0],
        source_binding_revision_id=s.group_issue["revision_id"],
        occurred_at=prepared.WHEN,
        allocations=[{"unit_id": s.ids["a"], "quantity_kg": "1"}],
    )


@pytest.mark.parametrize(
    "operation,actor",
    [
        ("PURCHASE", "purchase"),
        ("TRANSFER", "transfer"),
        ("ISSUE", "issue"),
        ("RETURN", "return_unit"),
        ("ALLOCATE", "allocate"),
    ],
)
def test_action_only_catalog_is_paginated_whitelisted_and_has_no_inventory_read(
    inventory_scene, operation, actor
):
    s = inventory_scene
    boot = data(s.inventory_clients[actor].get(s.base + "/bootstrap"))
    assert set(boot["member"]["permissions"]) == {s.inventory_actors[actor]}
    for kind in KINDS[operation]:
        response = read_options(s, actor, operation, kind)
        result = data(response)
        assert set(result) == {"operation", "kind", "items", "has_more", "next_cursor"}
        assert result["operation"] == operation and result["kind"] == kind
        assert result["items"], (operation, kind)
        assert all(set(row) == FIELDS[kind] for row in result["items"])
        assert "不得返回的供应商" not in response.text
    for path in [
        "/warehouses",
        "/feed-lots",
        "/inventory/balances",
        "/inventory/ledger",
        "/inventory/documents",
        "/material-issues",
        "/material-allocations",
        "/material-destination-summary",
    ]:
        assert s.inventory_clients[actor].get(s.base + path).status_code == 403


def test_action_combinations_company_and_resource_boundaries(inventory_scene):
    s = inventory_scene
    assert read_options(s, "read_only", "PURCHASE", "lots").status_code == 403
    assert read_options(s, "purchase", "RETURN", "sources").status_code == 403
    assert read_options(s, "purchase", "PURCHASE", "sources").status_code == 422
    assert read_options(s, "allocate", "ALLOCATE", "warehouses").status_code == 422
    rows = data(read_options(s, "issue", "ISSUE", "units"))["items"]
    assert {row["unit_id"] for row in rows} == {s.ids["a"], s.ids["b"]}
    foreign = prepared.PREFIX + "/organizations/" + s.ids["foreign_org"] + "/inventory/operation-options"
    assert (
        s.inventory_clients["purchase"]
        .get(foreign, params={"operation": "PURCHASE", "kind": "lots"})
        .status_code
        == 403
    )


def test_sources_preserve_original_bindings_and_do_not_require_group_or_warehouse_unnecessarily(
    inventory_scene,
):
    s = inventory_scene
    rows = data(read_options(s, "return_unit", "RETURN", "sources"))["items"]
    assert {row["source_kind"] for row in rows} == {"ISSUE", "ALLOCATION"}
    assert all(row["recipient_unit_id"] == s.ids["a"] for row in rows)
    assert all(row["from_warehouse_id"] == s.warehouse for row in rows)
    allocations = [row for row in rows if row["source_kind"] == "ALLOCATION"]
    assert allocations[0]["source_binding_revision_id"] == s.group_issue["revision_id"]
    rows = data(read_options(s, "allocate", "ALLOCATE", "sources"))["items"]
    assert all(row["source_kind"] == "ISSUE" and row["recipient_group_id"] == s.ids["group"] for row in rows)
    assert all(row["from_warehouse_id"] is None and row["from_warehouse_name"] is None for row in rows)
    assert {row["unit_id"] for row in data(read_options(s, "allocate", "ALLOCATE", "units"))["items"]} == {
        s.ids["a"],
        s.ids["b"],
    }


def test_cursor_binds_operation_kind_and_current_scope(inventory_scene):
    s = inventory_scene
    first = data(read_options(s, "purchase", "PURCHASE", "lots", limit=1))
    second = data(read_options(s, "purchase", "PURCHASE", "lots", limit=1, cursor=first["next_cursor"]))
    assert not second["has_more"] and first["items"][0]["lot_id"] != second["items"][0]["lot_id"]
    assert read_options(s, "purchase", "PURCHASE", "products", cursor=first["next_cursor"]).status_code == 409
    original = data(
        s.clients["owner"].get(
            s.base + "/inventory/operation-options",
            params={"operation": "PURCHASE", "kind": "lots", "limit": 1},
        )
    )
    assert (
        s.clients["owner"]
        .get(
            s.base + "/inventory/operation-options",
            params={"operation": "TRANSFER", "kind": "lots", "cursor": original["next_cursor"]},
        )
        .status_code
        == 409
    )
    first = data(read_options(s, "return_unit", "RETURN", "sources", limit=1))
    with s.owner() as connection:
        scopes = connection.execute(
            "UPDATE farm.member_scopes SET valid_until=now() WHERE organization_id=%s "
            "AND membership_id=%s AND unit_id=%s AND valid_until IS NULL RETURNING scope_id",
            (s.ids["org"], s.inventory_memberships["return_unit"], s.ids["a"]),
        ).fetchall()
    try:
        assert (
            read_options(s, "return_unit", "RETURN", "sources", cursor=first["next_cursor"]).status_code
            == 409
        )
    finally:
        with s.owner() as connection:
            connection.execute(
                "UPDATE farm.member_scopes SET valid_until=NULL WHERE organization_id=%s "
                "AND scope_id=ANY(%s::uuid[])",
                (s.ids["org"], [row[0] for row in scopes]),
            )


@pytest.mark.parametrize(
    "operation,actor",
    [
        ("PURCHASE", "purchase"),
        ("TRANSFER", "transfer"),
        ("ISSUE", "issue"),
        ("RETURN", "return_unit"),
        ("ALLOCATE", "allocate"),
    ],
)
def test_each_action_posts_once_and_can_read_own_receipt_without_inventory_read(
    inventory_scene, operation, actor
):
    s = inventory_scene
    path = "/material-allocations" if operation == "ALLOCATE" else "/inventory/documents"
    body = allocate_body(s) if operation == "ALLOCATE" else inventory_body(s, operation)
    if operation == "ALLOCATE":
        issued = s.post(
            "/inventory/documents",
            cmd(
                document_type="ISSUE",
                occurred_at=prepared.WHEN,
                lines=[
                    {
                        "lot_id": s.lot,
                        "quantity_kg": "1",
                        "from_warehouse_id": s.warehouse,
                        "recipient_group_id": s.ids["group"],
                    }
                ],
            ),
        )
        body.update(issue_line_id=issued["line_ids"][0], source_binding_revision_id=issued["revision_id"])
    original = database_counts(s)
    result = send(s, actor, path, body)
    before = database_counts(s)
    assert before[0] == original[0] + 1 and before[1] == original[1]
    delta = {"PURCHASE": 0, "TRANSFER": 1, "ISSUE": -1, "RETURN": 1, "ALLOCATE": 0}[operation]
    assert before[2] == original[2] + delta
    receipt = data(s.inventory_clients[actor].get(s.base + "/sync/receipts/" + body["client_command_id"]))
    assert receipt["replayed"]
    replay = send(s, actor, path, body)
    assert replay["replayed"] and database_counts(s) == before
    record = result["records"][0] if operation == "ALLOCATE" else result
    assert record["effect_status"] == "POSTED" and record["review_status"] == "PENDING"
    assert s.inventory_clients[actor].get(s.base + "/records/" + record["record_id"]).status_code == 403
    s.remember("inventory-" + operation, body, result)


@pytest.mark.parametrize(
    "actor,allocated,group", [("return_unit", True, False), ("return_group", False, True)]
)
def test_return_allocation_needs_only_unit_and_group_return_needs_only_group(
    inventory_scene, actor, allocated, group
):
    s = inventory_scene
    body = inventory_body(s, "RETURN", allocated=allocated, group=group)
    result = send(s, actor, "/inventory/documents", body)
    assert result["review_status"] == "PENDING"
    assert (
        data(s.inventory_clients[actor].get(s.base + "/sync/receipts/" + body["client_command_id"]))[
            "record_id"
        ]
        == result["record_id"]
    )


@pytest.mark.parametrize(
    "allocated,group,actor,resource",
    [
        (False, False, "return_unit", "unit"),
        (True, False, "return_unit", "unit"),
        (False, True, "return_group", "group"),
    ],
)
def test_return_receipt_and_post_replay_recheck_original_recipient_scope(
    inventory_scene, allocated, group, actor, resource
):
    s = inventory_scene
    body = inventory_body(s, "RETURN", allocated=allocated, group=group)
    send(s, actor, "/inventory/documents", body)
    before = database_counts(s)
    identity = s.ids["a"] if resource == "unit" else s.ids["group"]
    with s.owner() as connection:
        scopes = connection.execute(
            "UPDATE farm.member_scopes SET valid_until=now() WHERE organization_id=%s "
            f"AND membership_id=%s AND {resource}_id=%s AND valid_until IS NULL RETURNING scope_id",
            (s.ids["org"], s.inventory_memberships[actor], identity),
        ).fetchall()
    try:
        assert data(read_options(s, actor, "RETURN", "warehouses"))["items"], "原仓权限仍在"
        for response in [
            s.inventory_clients[actor].get(s.base + "/sync/receipts/" + body["client_command_id"]),
            s.inventory_clients[actor].post(s.base + "/inventory/documents", json=body),
        ]:
            assert response.status_code == 404, response.text
        assert database_counts(s) == before
    finally:
        with s.owner() as connection:
            connection.execute(
                "UPDATE farm.member_scopes SET valid_until=NULL WHERE organization_id=%s "
                "AND scope_id=ANY(%s::uuid[])",
                (s.ids["org"], [row[0] for row in scopes]),
            )


def test_frozen_allocation_source_does_not_rebind_to_corrected_issue(inventory_scene):
    s = inventory_scene
    issued = s.post(
        "/inventory/documents",
        cmd(
            document_type="ISSUE",
            occurred_at=prepared.WHEN,
            lines=[
                {
                    "from_warehouse_id": s.warehouse,
                    "lot_id": s.lot,
                    "quantity_kg": "10",
                    "recipient_group_id": s.ids["group"],
                }
            ],
        ),
    )
    allocation = s.post(
        "/material-allocations",
        cmd(
            issue_line_id=issued["line_ids"][0],
            source_binding_revision_id=issued["revision_id"],
            occurred_at=prepared.WHEN,
            allocations=[{"unit_id": s.ids["a"], "quantity_kg": "5"}],
        ),
    )["records"][0]
    payload = data(s.clients["owner"].get(s.base + "/records/" + issued["record_id"]))["payload"]
    payload["lines"][0]["lot_id"] = s.second_lot
    s.post(
        "/records/" + issued["record_id"] + "/corrections",
        cmd(expected_version=1, reason="合成领料批号更正", inventory=payload),
        expected=200,
    )
    rows = data(read_options(s, "return_unit", "RETURN", "sources"))["items"]
    source = next(row for row in rows if row["allocation_id"] == allocation["record_id"])
    assert source["lot_id"] == s.lot and source["source_binding_revision_id"] == issued["revision_id"]
    body = inventory_body(s, "RETURN")
    body["lines"][0].update(
        return_issue_line_id=issued["line_ids"][0],
        return_issue_revision_id=issued["revision_id"],
        return_allocation_id=allocation["record_id"],
        return_allocation_revision_id=allocation["revision_id"],
    )
    result = send(s, "return_unit", "/inventory/documents", body)
    assert any(row["reason_code"] == "SOURCE_BINDING_CHANGED" for row in result["discrepancies"])


def test_current_function_revocation_blocks_catalog_and_own_inventory_receipt(inventory_scene):
    s = inventory_scene
    body = inventory_body(s, "PURCHASE")
    send(s, "purchase", "/inventory/documents", body)
    before = database_counts(s)
    with s.owner() as connection:
        connection.execute(
            "UPDATE farm.member_permission_overrides SET allowed=false WHERE organization_id=%s "
            "AND membership_id=%s AND permission_code='inventory.purchase'",
            (s.ids["org"], s.inventory_memberships["purchase"]),
        )
    try:
        assert read_options(s, "purchase", "PURCHASE", "lots").status_code == 403
        assert (
            s.inventory_clients["purchase"]
            .get(s.base + "/sync/receipts/" + body["client_command_id"])
            .status_code
            == 403
        )
        assert (
            s.inventory_clients["purchase"].post(s.base + "/inventory/documents", json=body).status_code
            == 403
        )
        assert database_counts(s) == before
    finally:
        with s.owner() as connection:
            connection.execute(
                "UPDATE farm.member_permission_overrides SET allowed=true WHERE organization_id=%s "
                "AND membership_id=%s AND permission_code='inventory.purchase'",
                (s.ids["org"], s.inventory_memberships["purchase"]),
            )


def test_inventory_read_keeps_existing_own_receipt_access_after_action_revoked(inventory_scene):
    s = inventory_scene
    body = inventory_body(s, "PURCHASE")
    result = send(s, "purchase", "/inventory/documents", body)
    before = database_counts(s)
    with s.owner() as connection:
        connection.execute(
            "UPDATE farm.member_permission_overrides SET allowed=(permission_code='inventory.read') "
            "WHERE organization_id=%s AND membership_id=%s "
            "AND permission_code IN ('inventory.purchase','inventory.read')",
            (s.ids["org"], s.inventory_memberships["purchase"]),
        )
    try:
        receipt = data(
            s.inventory_clients["purchase"].get(s.base + "/sync/receipts/" + body["client_command_id"])
        )
        assert receipt["record_id"] == result["record_id"] and receipt["replayed"]
        assert (
            s.inventory_clients["purchase"].post(s.base + "/inventory/documents", json=body).status_code
            == 403
        )
        assert database_counts(s) == before
    finally:
        with s.owner() as connection:
            connection.execute(
                "UPDATE farm.member_permission_overrides SET allowed=(permission_code='inventory.purchase') "
                "WHERE organization_id=%s AND membership_id=%s "
                "AND permission_code IN ('inventory.purchase','inventory.read')",
                (s.ids["org"], s.inventory_memberships["purchase"]),
            )


def test_return_receipt_checks_its_original_revision_after_current_source_changes(inventory_scene):
    s = inventory_scene
    body = inventory_body(s, "RETURN")
    original = send(s, "return_unit", "/inventory/documents", body)
    issued_b = s.post(
        "/inventory/documents",
        cmd(
            document_type="ISSUE",
            occurred_at=prepared.WHEN,
            lines=[
                {
                    "lot_id": s.lot,
                    "quantity_kg": "10",
                    "from_warehouse_id": s.warehouse,
                    "recipient_unit_id": s.ids["b"],
                }
            ],
        ),
    )
    payload = data(s.clients["owner"].get(s.base + "/records/" + original["record_id"]))["payload"]
    payload["lines"][0].update(
        return_issue_line_id=issued_b["line_ids"][0], return_issue_revision_id=issued_b["revision_id"]
    )
    changed = s.post(
        "/records/" + original["record_id"] + "/corrections",
        cmd(
            expected_version=1,
            reason="合成退料原A来源更正为B来源",
            inventory=payload,
        ),
        expected=200,
    )
    assert changed["revision"] == 2
    actor = data(s.inventory_clients["return_unit"].get(s.base + "/bootstrap"))["member"]["user_id"]
    with s.owner() as connection:
        response = connection.execute(
            "SELECT response FROM farm.command_receipts WHERE organization_id=%s "
            "AND actor_id=%s AND client_command_id=%s",
            (s.ids["org"], actor, body["client_command_id"]),
        ).fetchone()[0]
        b_scope = connection.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "VALUES(%s,%s,%s,%s) RETURNING scope_id",
            (s.ids["org"], s.inventory_memberships["return_unit"], s.ids["b"], s.ids["owner"]),
        ).fetchone()[0]

    repository = PostgresFarmRepository(s.runtime)

    def authorize(value):
        return repository.run(actor, s.ids["org"], lambda tx: warehouse.authorize_return_receipt(tx, value))

    legacy = {key: value for key, value in response.items() if key != "revision_id"}
    a_scopes = []
    try:
        found = data(
            s.inventory_clients["return_unit"].get(s.base + "/sync/receipts/" + body["client_command_id"])
        )
        assert found["revision"] == 1
        # 兼容输入只在runtime真SQL helper中传入，不更新不可变成功回执。
        assert authorize(legacy) is None
        with s.owner() as connection:
            a_scopes = connection.execute(
                "UPDATE farm.member_scopes SET valid_until=now() WHERE organization_id=%s "
                "AND membership_id=%s AND unit_id=%s AND valid_until IS NULL RETURNING scope_id",
                (s.ids["org"], s.inventory_memberships["return_unit"], s.ids["a"]),
            ).fetchall()
        assert len(a_scopes) == 1
        assert set(
            data(s.inventory_clients["return_unit"].get(s.base + "/bootstrap"))["member"]["permissions"]
        ) == {"inventory.return"}
        sources = data(read_options(s, "return_unit", "RETURN", "sources"))["items"]
        assert any(row["issue_line_id"] == issued_b["line_ids"][0] for row in sources)
        assert data(read_options(s, "return_unit", "RETURN", "warehouses"))["items"]
        before = database_counts(s)
        for found in [
            s.inventory_clients["return_unit"].get(s.base + "/sync/receipts/" + body["client_command_id"]),
            s.inventory_clients["return_unit"].post(s.base + "/inventory/documents", json=body),
        ]:
            assert found.status_code == 404, found.text
        for stored in [legacy, {**legacy, "revision": True}, {**legacy, "revision": 999999}]:
            with pytest.raises(FarmError) as error:
                authorize(stored)
            assert error.value.status == (404 if stored is legacy else 409)
            if stored is not legacy:
                assert error.value.code == "RECEIPT_VERSION_UNAVAILABLE"
            assert database_counts(s) == before
    finally:
        with s.owner() as connection:
            connection.execute(
                "UPDATE farm.member_scopes SET valid_until=NULL WHERE organization_id=%s "
                "AND scope_id=ANY(%s::uuid[])",
                (s.ids["org"], [row[0] for row in a_scopes]),
            )
            connection.execute(
                "UPDATE farm.member_scopes SET valid_until=now() WHERE organization_id=%s AND scope_id=%s",
                (s.ids["org"], b_scope),
            )
