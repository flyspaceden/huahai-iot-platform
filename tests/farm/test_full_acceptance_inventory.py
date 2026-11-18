"""在本轮独立逻辑库复用库存断言，不改旧审计库的固定守卫。"""

import hashlib
import io
import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
import test_inventory_revision_consistency as inventory_cases
import test_inventory_scenario_audit_returns as return_cases
import test_photo_capture_dates as photo_cases
from PIL import Image
from psycopg.conninfo import conninfo_to_dict

isolated_scene = photo_cases.scene
inventory = inventory_cases.inventory
test_full_group_return_is_not_counted_twice = (
    return_cases.test_group_return_discrepancy_counts_allocated_and_unallocated_return_once
)
test_full_purchase_to_feed_to_return_and_reversal = (
    return_cases.test_purchase_transfer_allocate_feed_return_and_source_reversal_keep_separate_ledgers
)
test_full_formula_reference_never_changes_actual_feed = (
    return_cases.test_reference_formula_day_one_and_manual_correction_do_not_change_actual_feed
)


@pytest.fixture
def audited_inventory(request):
    names = ("HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE")
    if not all(os.environ.get(name) for name in names):
        pytest.skip("等待本轮独立逻辑库，不回落旧审计库")
    assert os.environ.get("HUAI_FARM_REHEARSAL_PORT") == "55492"
    assert not any(os.environ.get(name) for name in ("PGSERVICE", "PGHOSTADDR", "PGOPTIONS"))
    dsns = [Path(os.environ[name]).read_text().strip() for name in names]
    for dsn in dsns:
        setting = conninfo_to_dict(dsn)
        assert setting["host"] == "127.0.0.1" and setting["port"] == "55492"
        assert setting["dbname"] == "huahai_farm_audit_logic_20261108"
        assert not setting.get("service") and not setting.get("options")
        assert setting.get("hostaddr") in {None, "", "127.0.0.1"}
    with psycopg.connect(dsns[1]) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        proof = connection.execute(
            "SELECT current_database(),session_user,current_user,rolsuper,rolbypassrls,"
            "(SELECT oid FROM pg_database WHERE datname=current_database()) "
            "FROM pg_roles WHERE rolname=current_user"
        ).fetchone()
        assert proof == (
            "huahai_farm_audit_logic_20261108",
            "huahai_farm_runtime",
            "huahai_farm_runtime",
            False,
            False,
            26239,
        )
        request.node.user_properties.append(("database_role_proof", proof))
    return request.getfixturevalue("inventory")


def test_full_photo_ambiguity_is_not_narrowed_to_employee_scope_and_unique_other_base_is_allowed(
    audited_inventory,
    request,
):
    ids, owner_path, _, clients, base, post, _ = request.getfixturevalue("isolated_scene")
    with psycopg.connect(owner_path.read_text().strip()) as connection:
        connection.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "SELECT organization_id,membership_id,%s,%s FROM farm.company_memberships "
            "WHERE organization_id=%s AND user_id=%s",
            (ids["ua"], ids["user"], ids["org"], ids["peer"]),
        )
    for key in ("ua", "ub"):
        post(
            "/units/" + ids[key] + "/geometry-versions",
            {
                "expected_version": 1,
                "coordinate_system": "WGS84",
                "accuracy_m": "1",
                "source": "完整验收合成重叠范围",
                "valid_from": "2026-01-01T00:00:00Z",
                "polygon": [[120, 30], [120.002, 30], [120.002, 30.002], [120, 30.002], [120, 30]],
            },
            200,
        )
    employee = clients[1]

    def upload():
        image = io.BytesIO()
        Image.new("RGB", (4, 4), "green").save(image, format="PNG")
        content = image.getvalue()
        response = employee.post(
            base + "/media/upload-tickets",
            json={
                "client_asset_id": str(uuid4()),
                "content_type": "image/png",
                "byte_size": len(content),
            },
        )
        assert response.status_code == 201, response.text
        ticket = response.json()["data"]
        response = employee.put(ticket["upload_url"], content=content, headers={"Content-Type": "image/png"})
        assert response.status_code == 200, response.text
        response = employee.post(
            base + "/media/" + ticket["asset_id"] + "/complete",
            json={
                "client_command_id": str(uuid4()),
                "sha256": hashlib.sha256(content).hexdigest(),
            },
        )
        assert response.status_code == 200, response.text
        response = employee.post(
            base + "/photos",
            json={
                "client_command_id": str(uuid4()),
                "asset_id": ticket["asset_id"],
                "capture_kind": "ALBUM",
                "capture_at": "2026-10-15T16:30:00Z",
                "time_source": "USER_REPORTED",
                "latitude": 30.001,
                "longitude": 120.001,
                "coordinate_system": "WGS84",
                "accuracy_m": "1",
                "note": "完整验收合成坐标和照片，不是现场资料",
            },
        )
        assert response.status_code == 201, response.text
        response = employee.get(base + "/photos/" + response.json()["data"]["photo_id"])
        assert response.status_code == 200, response.text
        return response.json()["data"]

    ambiguous = upload()
    assert ambiguous["assignment_state"] == "UNASSIGNED" and ambiguous["unit_id"] is None
    post(
        "/units/" + ids["ua"] + "/geometry-versions",
        {
            "expected_version": 2,
            "coordinate_system": "WGS84",
            "accuracy_m": "1",
            "source": "完整验收合成范围修正",
            "valid_from": "2026-10-01T00:00:00Z",
            "polygon": [[121, 31], [121.002, 31], [121.002, 31.002], [121, 31.002], [121, 31]],
        },
        200,
    )
    response = employee.get(base + "/photos/" + ambiguous["photo_id"])
    assert response.status_code == 200, response.text
    resolved, new = response.json()["data"], upload()
    for photo in (resolved, new):
        assert photo["unit_id"] == ids["ub"] and photo["assignment_state"] == "UNIT_CYCLE"
        assert photo["capture_local_date"] == "2026-10-15" and photo["time_zone"] == "America/New_York"
        assert photo["batch_contexts"] == []
    assert employee.get(base + "/units/" + ids["ub"] + "/workspace").status_code in {403, 404}
