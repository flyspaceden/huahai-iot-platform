"""显式临时审计库：发生组统计、离线补传和当前塘授权，不seed现库。"""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import psycopg
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401
from test_structure_move_rehearsal_postgres import moved_scene as moved_scene  # noqa: F401

from huahai_iot_farm import overview
from huahai_iot_farm.permissions import PERMISSION_CODES
from huahai_iot_farm.structure_move import UnitGroupMove, move


def test_occurrence_group_totals_keep_old_feed_photos_and_late_records_after_move(moved_scene):
    ids, owner_path, _, _, post, photo, run, second = moved_scene
    before = datetime.now(UTC)
    warehouse = post(
        "/warehouses", {"name": "发生组测试仓", "warehouse_type": "BASE", "station_id": ids["a"]}
    )["warehouse_id"]
    product = post("/feed-products", {"name": "发生组测试饲料", "brand": "测试"})["product_id"]
    lot = post("/feed-lots", {"product_id": product, "lot_number": str(uuid4())})["lot_id"]

    def document(kind, **directions):
        return post(
            "/inventory/documents",
            {
                "document_type": kind,
                "occurred_at": before.isoformat(),
                "lines": [{"lot_id": lot, "quantity_kg": "1000", **directions}],
            },
        )

    document("PURCHASE", to_warehouse_id=warehouse)
    issued = document("ISSUE", from_warehouse_id=warehouse, recipient_unit_id=ids["ua"])

    def feed(quantity, when):
        return post(
            "/production/events",
            {
                "event_type": "FEED",
                "unit_id": ids["ua"],
                "occurred_at": when.isoformat(),
                "feeds": [
                    {
                        "issue_line_id": issued["line_ids"][0],
                        "source_binding_revision_id": issued["revision_id"],
                        "lot_id": lot,
                        "quantity_kg": quantity,
                    }
                ],
            },
        )

    feed("100", before)
    post(
        "/units/" + ids["ua"] + "/geometry-versions",
        {
            "expected_version": 1,
            "coordinate_system": "WGS84",
            "accuracy_m": "1",
            "source": "独立发生组合成范围",
            "valid_from": before.isoformat(),
            "polygon": [[120, 30], [120.01, 30], [120.01, 30.01], [120, 30.01], [120, 30]],
        },
        200,
    )

    def capture(when):
        return photo(
            when.isoformat(), latitude=30.005, longitude=120.005, coordinate_system="WGS84", accuracy_m="1"
        )

    capture(before)
    unit = run(lambda tx: tx.resource("unit", ids["ua"]))
    run(
        lambda tx: move(
            tx,
            ids["ua"],
            UnitGroupMove(
                client_command_id=uuid4(),
                expected_version=unit["version"],
                group_id=second,
                reason="午间换组",
            ),
        )
    )

    def summary(actor=None, **filters):
        return run(lambda tx: overview.read(tx, **filters), actor=actor)

    old = summary(group_id=ids["ga"])
    assert Decimal(old["modules"]["production"]["today_feed_kg"]) == 100
    assert old["modules"]["production"]["today_event_count"] == 1
    assert old["modules"]["photos"]["today_count"] == 1
    assert old["coverage"]["selected_unit_count"] == 0, "当前塘清单不把A搬回旧组"
    assert old["modules"]["production"]["active_cycle_count"] == 0
    after = datetime.now(UTC)
    feed("10", before)
    feed("20", after)
    capture(before)
    capture(after)
    with psycopg.connect(owner_path.read_text().strip()) as owner:
        owner.execute(
            "INSERT INTO farm.company_reviewers(organization_id,user_id,assigned_by) VALUES(%s,%s,%s)",
            (ids["org"], ids["user"], ids["user"]),
        )
    old, new, unit = summary(group_id=ids["ga"]), summary(group_id=second), summary(unit_id=ids["ua"])
    assert [s["modules"]["review"]["pending_count"] for s in [old, new]] == [3, 1]

    assert [Decimal(s["modules"]["production"]["today_feed_kg"]) for s in [old, new, unit]] == [110, 20, 130]
    assert [s["modules"]["production"]["today_event_count"] for s in [old, new, unit]] == [2, 1, 3]
    assert [s["modules"]["photos"]["today_count"] for s in [old, new, unit]] == [2, 1, 3]
    assert new["modules"]["production"]["active_cycle_count"] == 1
    assert new["modules"]["production"]["aggregation_basis"] == "OCCURRENCE_GROUP"
    assert old["modules"]["production"]["unproven_group_excluded"]
    with psycopg.connect(owner_path.read_text().strip()) as owner:
        owner.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,group_id,granted_by) "
            "SELECT organization_id,membership_id,%s,%s FROM farm.company_memberships "
            "WHERE organization_id=%s AND user_id=%s",
            (ids["ga"], ids["user"], ids["org"], ids["peer"]),
        )
    hidden = summary(actor=ids["peer"], group_id=ids["ga"])
    assert hidden["modules"]["production"]["today_feed_kg"] is None
    assert (
        hidden["modules"]["production"]["today_event_count"]
        == hidden["modules"]["photos"]["today_count"]
        == 0
    )
    with psycopg.connect(owner_path.read_text().strip()) as owner:
        owner.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "SELECT organization_id,membership_id,%s,%s FROM farm.company_memberships "
            "WHERE organization_id=%s AND user_id=%s",
            (ids["ua"], ids["user"], ids["org"], ids["peer"]),
        )
    assert (
        Decimal(summary(actor=ids["peer"], group_id=ids["ga"])["modules"]["production"]["today_feed_kg"])
        == 110
    )
    historic = run(lambda tx: overview.read(tx, group_id=ids["ga"], now=datetime(2026, 1, 1, 15, tzinfo=UTC)))
    # fixture首放发生在可证明区间之前，单塘保事实，不能伪造成该组的历史。
    assert historic["modules"]["production"]["today_event_count"] == 0
    assert (
        run(lambda tx: overview.read(tx, unit_id=ids["ua"], now=datetime(2026, 1, 1, 15, tzinfo=UTC)))[
            "modules"
        ]["production"]["today_event_count"]
        == 1
    )

    for table, key, identity in [
        ("farm.production_units", "unit_id", ids["ua"]),
        ("iot.stations", "station_id", ids["a"]),
    ]:
        with psycopg.connect(owner_path.read_text().strip()) as owner:
            owner.execute("UPDATE " + table + " SET status='INACTIVE' WHERE " + key + "=%s", (identity,))
        old, new, unit, company = (
            summary(group_id=ids["ga"]),
            summary(group_id=second),
            summary(unit_id=ids["ua"]),
            summary(),
        )
        assert [Decimal(s["modules"]["production"]["today_feed_kg"]) for s in [old, new, unit, company]] == [
            110,
            20,
            130,
            130,
        ]
        assert [s["modules"]["production"]["today_event_count"] for s in [old, new, unit, company]] == [
            2,
            1,
            3,
            3,
        ]
        assert [s["modules"]["photos"]["today_count"] for s in [old, new, unit, company]] == [2, 1, 3, 3]
        assert [s["modules"]["review"]["pending_count"] for s in [old, new]] == [3, 1]
        assert unit["units"]["items"] == [] and new["modules"]["production"]["active_cycle_count"] == 0
    with psycopg.connect(owner_path.read_text().strip()) as owner:
        owner.execute(
            "UPDATE farm.member_scopes SET valid_until=greatest(now(),valid_from) WHERE organization_id=%s AND unit_id=%s",
            (ids["org"], ids["ua"]),
        )
    revoked = summary(actor=ids["peer"], group_id=ids["ga"])
    assert revoked["modules"]["production"]["today_feed_kg"] is None
    assert (
        revoked["modules"]["production"]["today_event_count"]
        == revoked["modules"]["photos"]["today_count"]
        == 0
    )


def test_group_review_counts_direct_and_allocated_returns_using_bound_current_unit(moved_scene):
    ids, owner_path, _, _, post, _, run, second = moved_scene
    before = datetime.now(UTC)
    warehouse = post(
        "/warehouses", {"name": "发生组退料仓", "warehouse_type": "BASE", "station_id": ids["a"]}
    )["warehouse_id"]
    product = post("/feed-products", {"name": "发生组退料饲料", "brand": "测试"})["product_id"]
    lot = post("/feed-lots", {"product_id": product, "lot_number": str(uuid4())})["lot_id"]

    def document(kind, quantity, when, **directions):
        return post(
            "/inventory/documents",
            {
                "document_type": kind,
                "occurred_at": when.isoformat(),
                "lines": [{"lot_id": lot, "quantity_kg": quantity, **directions}],
            },
        )

    document("PURCHASE", "100", before, to_warehouse_id=warehouse)
    direct = document("ISSUE", "20", before, from_warehouse_id=warehouse, recipient_unit_id=ids["ua"])
    group_issue = document("ISSUE", "20", before, from_warehouse_id=warehouse, recipient_group_id=ids["ga"])
    allocation = post(
        "/material-allocations",
        {
            "issue_line_id": group_issue["line_ids"][0],
            "source_binding_revision_id": group_issue["revision_id"],
            "occurred_at": before.isoformat(),
            "allocations": [{"unit_id": ids["ua"], "quantity_kg": "10"}],
        },
    )["records"][0]
    unit = run(lambda tx: tx.resource("unit", ids["ua"]))
    run(
        lambda tx: move(
            tx,
            ids["ua"],
            UnitGroupMove(
                client_command_id=uuid4(),
                expected_version=unit["version"],
                group_id=second,
                reason="退料前调整分工",
            ),
        )
    )
    after = datetime.now(UTC)
    first_return = document(
        "RETURN",
        "5",
        after,
        to_warehouse_id=warehouse,
        return_issue_line_id=direct["line_ids"][0],
        return_issue_revision_id=direct["revision_id"],
    )
    allocated_return = document(
        "RETURN",
        "5",
        after,
        to_warehouse_id=warehouse,
        return_issue_line_id=group_issue["line_ids"][0],
        return_issue_revision_id=group_issue["revision_id"],
        return_allocation_id=allocation["record_id"],
        return_allocation_revision_id=allocation["revision_id"],
    )
    with psycopg.connect(owner_path.read_text().strip()) as owner:
        owner.execute(
            "INSERT INTO farm.company_reviewers(organization_id,user_id,assigned_by) VALUES(%s,%s,%s)",
            (ids["org"], ids["user"], ids["user"]),
        )
        for record in [first_return, allocated_return]:
            owner.execute(
                "INSERT INTO farm.record_discrepancies(organization_id,record_id,revision_id,resource_kind,resource_id,reason_code) VALUES(%s,%s,%s,'UNIT',%s,'TEST_RETURN_GROUP')",
                (ids["org"], record["record_id"], record["revision_id"], ids["ua"]),
            )
    grouped = run(lambda tx: overview.read(tx, group_id=second))
    assert grouped["modules"]["review"]["pending_count"] == 2
    assert grouped["modules"]["review"]["discrepancy_count"] == 2
    # 有仓库/组目录权限但无塘读取范围时，不能借冻结组把退料计入越权摘要。
    with psycopg.connect(owner_path.read_text().strip()) as owner:
        owner.execute(
            "UPDATE farm.company_memberships SET scope_mode='ALL_COMPANY' WHERE organization_id=%s AND user_id=%s",
            (ids["org"], ids["peer"]),
        )
        owner.execute(
            "INSERT INTO farm.company_reviewers(organization_id,user_id,assigned_by) VALUES(%s,%s,%s)",
            (ids["org"], ids["peer"], ids["user"]),
        )
        for permission in PERMISSION_CODES:
            owner.execute(
                "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,updated_by) SELECT organization_id,membership_id,%s,%s,%s FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
                (permission, permission in {"inventory.read"}, ids["user"], ids["org"], ids["peer"]),
            )
    restricted = run(lambda tx: overview.read(tx, group_id=second), actor=ids["peer"])
    assert restricted["modules"]["review"]["discrepancy_count"] == 0
