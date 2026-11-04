"""分料说明／只读详情；PG写入仅允许Root准备好的105独立克隆库。"""

import json
import os
import re
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

import pytest
import test_inventory_operation_options_postgres as inventory_options
import test_operational_permissions_postgres as prepared
from test_inventory_operation_options_postgres import (
    inventory_scene as inventory_options_scene,  # noqa: F401 -- 复用正常HTTP及独立角色fixture。
)
from test_operational_permissions_postgres import (
    cmd,
    data,
)
from test_operational_permissions_postgres import (
    operation_scene as prepared_scene,  # noqa: F401 -- inventory fixture按名请求。
)

from huahai_iot_farm import warehouse
from huahai_iot_farm.repository import FarmError, digest

ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = ROOT / ".local/allocation-note-20261025"
ALLOCATION_FIELDS = {
    "allocation_id",
    "revision_id",
    "source_issue_line_id",
    "source_binding_revision_id",
    "from_group_id",
    "from_group_name",
    "unit_id",
    "unit_name",
    "station_id",
    "lot_id",
    "lot_number",
    "feed_name",
    "brand",
    "quantity_kg",
    "note",
}
NOTE = "库存连续流程·分料A塘12.125公斤B塘8.5公斤\n现场说明按原样保存"


def test_missing_note_storage_fails_before_any_allocation_write():
    class NotReady:
        def require(self, permission):
            assert permission == "allocations.create"

        def one(self, query):
            assert "pg_attribute" in query and "attname='note'" in query
            return {"ready": False}

    with pytest.raises(FarmError) as caught:
        warehouse.allocate(NotReady(), None)
    assert caught.value.code == "ALLOCATION_NOTE_STORAGE_NOT_READY"
    assert caught.value.status == 503


@pytest.fixture(scope="module")
def note_artifacts():
    if os.environ.get("HUAI_FARM_ALLOCATION_NOTE_CLONE") != "1":
        pytest.skip("须显式启用105独立克隆库；不得向原规则中心专库写新分料")
    target = json.loads((ROOT / ".local/inventory-operation-20261025/clone-target.json").read_text())
    assert target["state"] == "SCHEMA_READY_105"
    assert target["created_by_this_task"] is True
    assert target["host"] == "127.0.0.1" and target["port"] == 55461
    assert target["source_database"] == "huahai_farm_audit_rulecenter_36cd8b7732"
    assert re.fullmatch(r"huahai_farm_audit_allocation_note_20261025_[0-9a-f]{10}", target["database"])
    _, _, database = prepared.guarded_connections()
    assert database == target["database"] and database != target["source_database"]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(inventory_options, "ARTIFACTS", ARTIFACTS)
        yield


@pytest.fixture(scope="module")
def note_scene(note_artifacts, inventory_options_scene):  # noqa: F811 -- pytest注入导入的fixture。
    s = inventory_options_scene
    s.notes_source = s.post(
        "/inventory/documents",
        cmd(
            document_type="ISSUE",
            occurred_at=prepared.WHEN,
            note="分料说明专项合成领料",
            lines=[
                {
                    "lot_id": s.lot,
                    "quantity_kg": "50",
                    "from_warehouse_id": s.warehouse,
                    "recipient_group_id": s.ids["group"],
                }
            ],
        ),
    )
    return s


def counts(s):
    with s.owner() as connection:
        return connection.execute(
            "SELECT (SELECT count(*) FROM farm.business_records WHERE organization_id=%s),"
            "(SELECT count(*) FROM farm.material_allocations WHERE organization_id=%s),"
            "(SELECT count(*) FROM farm.inventory_ledger WHERE organization_id=%s),"
            "(SELECT count(*) FROM farm.material_uses WHERE organization_id=%s),"
            "(SELECT coalesce(sum(quantity_delta_kg),0) FROM farm.inventory_ledger WHERE organization_id=%s)",
            (s.ids["org"],) * 5,
        ).fetchone()


def allocation_body(s, note=NOTE):
    return cmd(
        issue_line_id=s.notes_source["line_ids"][0],
        source_binding_revision_id=s.notes_source["revision_id"],
        occurred_at=prepared.WHEN,
        note=note,
        allocations=[
            {"unit_id": s.ids["a"], "quantity_kg": "12.125"},
            {"unit_id": s.ids["b"], "quantity_kg": "8.5"},
        ],
    )


@pytest.fixture(scope="module")
def noted_allocation(note_scene):
    s = note_scene
    body = allocation_body(s)
    before = counts(s)
    result = data(s.inventory_clients["allocate"].post(s.base + "/material-allocations", json=body), 201)
    after = counts(s)
    assert after[:2] == (before[0] + 2, before[1] + 2)
    assert after[2:] == before[2:], "分料不能重复扣仓或生成投喂事实"
    s.remember("allocation-with-saved-note", body, result)
    return s, body, result


def test_http_note_is_saved_per_target_and_exposed_only_as_readonly_projection(noted_allocation):
    s, body, result = noted_allocation
    assert len(result["records"]) == 2
    for line, row in zip(body["allocations"], result["records"], strict=True):
        detail = data(s.clients["owner"].get(s.base + "/records/" + row["record_id"]))
        assert detail["payload"] is None
        assert detail["revision"] == 1 and detail["review_status"] == "PENDING"
        assert detail["current_revision"]["reason"] is None
        assert detail["current_revision"]["payload_hash"] == digest({**line, "note": NOTE})
        projection = detail["allocation"]
        assert set(projection) == ALLOCATION_FIELDS
        assert projection["allocation_id"] == row["record_id"]
        assert projection["revision_id"] == row["revision_id"]
        assert projection["source_issue_line_id"] == body["issue_line_id"]
        assert projection["source_binding_revision_id"] == body["source_binding_revision_id"]
        assert projection["from_group_id"] == s.ids["group"]
        assert projection["from_group_name"] == "合成组-同基地"
        assert projection["unit_id"] == line["unit_id"]
        assert projection["unit_name"] == ("合成塘-A" if line["unit_id"] == s.ids["a"] else "合成塘-B")
        assert projection["station_id"] == s.ids["station"]
        assert projection["lot_id"] == s.lot and projection["lot_number"] == "十月合成批号"
        assert projection["feed_name"] == "合成育成料" and projection["brand"] == "合成品牌"
        assert isinstance(projection["quantity_kg"], str)
        assert Decimal(projection["quantity_kg"]) == Decimal(line["quantity_kg"])
        assert projection["note"] == NOTE
        with s.owner() as connection:
            saved = connection.execute(
                "SELECT note,quantity_kg FROM farm.material_allocations "
                "WHERE organization_id=%s AND revision_id=%s",
                (s.ids["org"], row["revision_id"]),
            ).fetchone()
        assert saved == (NOTE, Decimal(line["quantity_kg"]))
        assert s.inventory_clients["allocate"].get(s.base + "/records/" + row["record_id"]).status_code == 403


def test_same_uuid_replays_saved_note_and_changed_note_conflicts_without_second_posting(noted_allocation):
    s, body, result = noted_allocation
    before = counts(s)
    replayed = data(s.inventory_clients["allocate"].post(s.base + "/material-allocations", json=body), 201)
    assert replayed["replayed"] and replayed["records"] == result["records"]
    receipt = data(
        s.inventory_clients["allocate"].get(s.base + "/sync/receipts/" + body["client_command_id"])
    )
    assert receipt["records"] == result["records"]
    changed = deepcopy(body)
    changed["note"] = "不能用原UUID替换已经保存的说明"
    assert (
        s.inventory_clients["allocate"].post(s.base + "/material-allocations", json=changed).status_code
        == 409
    )
    assert counts(s) == before


@pytest.mark.parametrize("note", [None, "农" * 4000], ids=["null", "4000-characters"])
def test_null_and_maximum_note_are_preserved_while_oversize_is_rejected(note_scene, note):
    s = note_scene
    body = allocation_body(s, note)
    body["allocations"] = [{"unit_id": s.ids["a"], "quantity_kg": "1"}]
    result = data(s.inventory_clients["allocate"].post(s.base + "/material-allocations", json=body), 201)
    detail = data(s.clients["owner"].get(s.base + "/records/" + result["records"][0]["record_id"]))
    assert detail["allocation"]["note"] == note
    invalid = allocation_body(s, "农" * 4001)
    before = counts(s)
    assert (
        s.inventory_clients["allocate"].post(s.base + "/material-allocations", json=invalid).status_code
        == 422
    )
    assert counts(s) == before
    with s.owner() as connection:
        constraint = connection.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid='farm.material_allocations'::regclass "
            "AND conname='material_allocations_note_length'",
        ).fetchone()[0]
    assert "char_length(note) <= 4000" in constraint


def test_projection_obeys_current_unit_scope_without_requiring_group_or_warehouse(noted_allocation):
    s, _, result = noted_allocation
    member = s.inventory_memberships["read_only"]
    a_record, b_record = [row["record_id"] for row in result["records"]]
    with s.owner() as connection:
        original = connection.execute(
            "DELETE FROM farm.member_scopes WHERE organization_id=%s AND membership_id=%s RETURNING "
            "station_id,group_id,unit_id,warehouse_id",
            (s.ids["org"], member),
        ).fetchall()
        connection.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "VALUES(%s,%s,%s,%s)",
            (s.ids["org"], member, s.ids["b"], s.ids["owner"]),
        )
    try:
        reader = s.inventory_clients["read_only"]
        detail = data(reader.get(s.base + "/records/" + b_record))
        assert detail["allocation"]["unit_id"] == s.ids["b"] and detail["allocation"]["note"] == NOTE
        assert reader.get(s.base + "/records/" + a_record).status_code == 404
        foreign = prepared.PREFIX + "/organizations/" + s.ids["foreign_org"] + "/records/" + b_record
        assert reader.get(foreign).status_code == 403
    finally:
        with s.owner() as connection:
            connection.execute(
                "DELETE FROM farm.member_scopes WHERE organization_id=%s AND membership_id=%s",
                (s.ids["org"], member),
            )
            for station, group, unit, warehouse_id in original:
                connection.execute(
                    "INSERT INTO farm.member_scopes"
                    "(organization_id,membership_id,station_id,group_id,unit_id,"
                    "warehouse_id,granted_by) VALUES(%s,%s,%s,%s,%s,%s,%s)",
                    (s.ids["org"], member, station, group, unit, warehouse_id, s.ids["owner"]),
                )


def test_review_keeps_saved_note_version_and_quantities_without_new_ledger(noted_allocation):
    s, _, result = noted_allocation
    row = result["records"][0]
    before = counts(s)
    body = cmd(revision=1, decision="VERIFIED", note="只复核已保存的分料说明和数量")
    reviewed = data(s.clients["owner"].post(s.base + "/records/" + row["record_id"] + "/reviews", json=body))
    assert reviewed["review_status"] == "VERIFIED"
    replayed = data(s.clients["owner"].post(s.base + "/records/" + row["record_id"] + "/reviews", json=body))
    assert replayed["replayed"]
    detail = data(s.clients["owner"].get(s.base + "/records/" + row["record_id"]))
    assert detail["revision"] == 1 and detail["review_status"] == "VERIFIED"
    assert detail["allocation"]["note"] == NOTE and Decimal(detail["allocation"]["quantity_kg"]) == Decimal(
        "12.125"
    )
    assert counts(s) == before
