"""027仅在显式临时审计库：换组、冻结事实和当前塘授权；不seed既有公司。"""

import os
from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401

from huahai_iot_farm.repository import FarmError, PostgresFarmRepository
from huahai_iot_farm.structure_move import UnitGroupMove, context, history, move


@pytest.fixture
def moved_scene(request):
    if not all(
        os.environ.get(name)
        for name in ["HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE"]
    ):
        pytest.skip("只在显式临时审计库运行027")
    ids, owner_path, connect, clients, base, post, photo = request.getfixturevalue("isolated_scene")
    repo = PostgresFarmRepository(connect)

    def run(callback, actor=None):
        return repo.run(actor or ids["user"], ids["org"], callback)

    second = post("/groups", {"station_id": ids["a"], "name": "换组目标二组"})["group_id"]
    return ids, owner_path, clients, base, post, photo, run, second


def test_group_move_freezes_production_photos_direct_issue_allocation_and_late_records(moved_scene):
    ids, owner_path, clients, base, post, photo, run, second = moved_scene
    before = datetime.now(UTC)
    event = post(
        "/production/events",
        {
            "event_type": "OBSERVATION",
            "unit_id": ids["ua"],
            "occurred_at": before.isoformat(),
            "note": "换组前",
        },
    )
    warehouse = post("/warehouses", {"name": "换组基地仓", "warehouse_type": "BASE", "station_id": ids["a"]})[
        "warehouse_id"
    ]
    product = post("/feed-products", {"name": "换组测试饲料", "brand": "测试"})["product_id"]
    lot = post("/feed-lots", {"product_id": product, "lot_number": str(uuid4())})["lot_id"]

    def document(kind, when, **directions):
        return post(
            "/inventory/documents",
            {
                "document_type": kind,
                "occurred_at": when.isoformat(),
                "lines": [
                    {"lot_id": lot, "quantity_kg": "100" if kind == "PURCHASE" else "20", **directions}
                ],
            },
        )

    document("PURCHASE", before, to_warehouse_id=warehouse)
    issued = document("ISSUE", before, from_warehouse_id=warehouse, recipient_unit_id=ids["ua"])
    group_issue = document("ISSUE", before, from_warehouse_id=warehouse, recipient_group_id=ids["ga"])
    allocated = post(
        "/material-allocations",
        {
            "issue_line_id": group_issue["line_ids"][0],
            "source_binding_revision_id": group_issue["revision_id"],
            "occurred_at": before.isoformat(),
            "allocations": [{"unit_id": ids["ua"], "quantity_kg": "10"}],
        },
    )
    post(
        "/units/" + ids["ua"] + "/geometry-versions",
        {
            "expected_version": 1,
            "coordinate_system": "WGS84",
            "accuracy_m": "1",
            "source": "独立换组合成范围",
            "valid_from": before.isoformat(),
            "polygon": [[120, 30], [120.01, 30], [120.01, 30.01], [120, 30.01], [120, 30]],
        },
        200,
    )
    pid = photo(
        before.isoformat(), latitude=30.005, longitude=120.005, coordinate_system="WGS84", accuracy_m="1"
    )
    initial_photo = clients[0].get(base + "/photos/" + pid).json()["data"]
    assert initial_photo["assignment_state"] == "UNIT_CYCLE"
    assert initial_photo["current_version"] == 1, "首次CREATE已自动归档，无人工修订"
    unit = run(lambda tx: tx.resource("unit", ids["ua"]))
    command = UnitGroupMove(
        client_command_id=uuid4(), expected_version=unit["version"], group_id=second, reason="同基地分工调整"
    )
    # 本fixture的管理职责不是最高权限身份，单独允许新动作；不修改scope。
    with psycopg.connect(owner_path.read_text().strip()) as c:
        c.execute(
            "INSERT INTO farm.member_permission_overrides "
            "(organization_id,membership_id,permission_code,allowed,updated_by) "
            "SELECT organization_id,membership_id,'structure.unit.move_group',true,user_id "
            "FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
            (ids["org"], ids["user"]),
        )
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,group_id,granted_by) "
            "SELECT organization_id,membership_id,%s,%s FROM farm.company_memberships "
            "WHERE organization_id=%s AND user_id=%s",
            (ids["ga"], ids["user"], ids["org"], ids["peer"]),
        )
    assert run(lambda tx: tx.record(event["record_id"]), actor=ids["peer"])
    changed = run(lambda tx: move(tx, ids["ua"], command))
    assert changed["unit"]["group_id"] == second
    assert run(lambda tx: move(tx, ids["ua"], command))["replayed"]
    with pytest.raises(FarmError):
        run(lambda tx: tx.record(event["record_id"]), actor=ids["peer"])
    with psycopg.connect(owner_path.read_text().strip()) as c:
        c.execute(
            "UPDATE farm.member_scopes SET valid_until=greatest(now(),valid_from) "
            "WHERE organization_id=%s AND membership_id=(SELECT membership_id "
            "FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s)",
            (ids["org"], ids["org"], ids["peer"]),
        )
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,group_id,granted_by) "
            "SELECT organization_id,membership_id,%s,%s FROM farm.company_memberships "
            "WHERE organization_id=%s AND user_id=%s",
            (second, ids["user"], ids["org"], ids["peer"]),
        )
    assert run(lambda tx: tx.record(event["record_id"]), actor=ids["peer"])
    after = datetime.now(UTC)
    late = post(
        "/production/events",
        {
            "event_type": "OBSERVATION",
            "unit_id": ids["ua"],
            "occurred_at": before.isoformat(),
            "note": "迟到补传",
        },
    )
    new = post(
        "/production/events",
        {
            "event_type": "OBSERVATION",
            "unit_id": ids["ua"],
            "occurred_at": after.isoformat(),
            "note": "换组后",
        },
    )
    later_photo = photo(
        after.isoformat(), latitude=30.005, longitude=120.005, coordinate_system="WGS84", accuracy_m="1"
    )
    later_issue = document("ISSUE", after, from_warehouse_id=warehouse, recipient_unit_id=ids["ua"])
    returned = document(
        "RETURN",
        after,
        to_warehouse_id=warehouse,
        return_issue_line_id=issued["line_ids"][0],
        return_issue_revision_id=issued["revision_id"],
    )
    for record, expected in [(event, ids["ga"]), (late, ids["ga"]), (new, second)]:
        row = run(
            lambda tx, record=record: tx.one(
                "SELECT frozen_group_id,group_context_basis FROM farm.production_event_lines "
                "WHERE revision_id=%s",
                (record["revision_id"],),
            )
        )
        assert row == {"frozen_group_id": expected, "group_context_basis": "PERIOD_FROZEN"}
    for record, expected in [(issued, ids["ga"]), (later_issue, second), (returned, second)]:
        row = run(
            lambda tx, record=record: tx.one(
                "SELECT frozen_group_id FROM farm.inventory_line_versions WHERE revision_id=%s",
                (record["revision_id"],),
            )
        )
        assert row["frozen_group_id"] == expected
    allocation = run(
        lambda tx: tx.one(
            "SELECT from_group_id,frozen_group_id FROM farm.material_allocations WHERE revision_id=%s",
            (allocated["records"][0]["revision_id"],),
        )
    )
    assert allocation == {"from_group_id": ids["ga"], "frozen_group_id": ids["ga"]}
    archived = run(
        lambda tx: tx.one(
            "SELECT a.frozen_group_id FROM farm.photo_records p "
            "JOIN farm.photo_assignment_revisions a ON a.assignment_id=p.current_assignment_id "
            "WHERE p.photo_id=%s",
            (pid,),
        )
    )
    assert archived["frozen_group_id"] == ids["ga"]
    assert (
        run(
            lambda tx: tx.one(
                "SELECT a.frozen_group_id FROM farm.photo_records p "
                "JOIN farm.photo_assignment_revisions a ON a.assignment_id=p.current_assignment_id "
                "WHERE p.photo_id=%s",
                (later_photo,),
            )
        )["frozen_group_id"]
        == second
    )

    assert run(lambda tx: context(tx, ids["ua"], datetime(2000, 1, 1, tzinfo=UTC)))["basis"] == "UNPROVEN"
    assert len(run(lambda tx: history(tx, ids["ua"]))) == 2
    for sql in [
        "UPDATE farm.production_units SET group_id=%s,version=version+1 WHERE unit_id=%s",
        "UPDATE farm.unit_group_history SET reason='overwrite' WHERE to_group_id=%s AND unit_id=%s",
    ]:
        with pytest.raises(psycopg.Error):
            run(lambda tx, sql=sql: tx.execute(sql, (ids["ga"], ids["ua"])))


def test_move_rejects_cross_base_and_stale_version_without_rewriting_history(moved_scene):
    ids, owner_path, _, _, _, _, run, second = moved_scene
    with psycopg.connect(owner_path.read_text().strip()) as owner:
        owner.execute(
            "INSERT INTO farm.member_permission_overrides "
            "(organization_id,membership_id,permission_code,allowed,updated_by) "
            "SELECT organization_id,membership_id,'structure.unit.move_group',true,user_id "
            "FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
            (ids["org"], ids["user"]),
        )
    for target, version in [(ids["gb"], 1), (second, 999)]:
        with pytest.raises(FarmError):
            run(
                lambda tx, version=version, target=target: move(
                    tx,
                    ids["ua"],
                    UnitGroupMove(
                        client_command_id=uuid4(),
                        expected_version=version,
                        group_id=target,
                        reason="非法目标或旧版本",
                    ),
                )
            )
    assert run(lambda tx: tx.resource("unit", ids["ua"]))["group_id"] == ids["ga"]
    assert len(run(lambda tx: history(tx, ids["ua"]))) == 1
