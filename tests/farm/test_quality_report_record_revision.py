"""报告证据使用冻结的生产/库存修订；只执行内存SQL，不连接业务数据库。"""

import sqlite3
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_farm import quality_reports
from huahai_iot_farm.api import PREFIX, install_farm_routes
from huahai_iot_farm.repository import Tx, fail
from huahai_iot_farm.service import FarmService


@pytest.mark.parametrize(
    "kind,permission,table,return_source",
    [
        ("MORTALITY", "production.read", "production", None),
        ("ISSUE", "inventory.read", "inventory", None),
        ("RETURN", "inventory.read", "inventory", "unit"),
        ("RETURN", "inventory.read", "inventory", "allocation"),
    ],
)
def test_report_opens_exact_typed_revision_and_rechecks_old_resources(
    tmp_path, monkeypatch, kind, permission, table, return_source
):
    org, actor, record, first, current, old_unit, new_unit, warehouse = (str(uuid4()) for _ in range(8))
    day = "2026-11-01T08:00:00Z"
    with sqlite3.connect(":memory:", check_same_thread=False) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            ATTACH DATABASE ':memory:' AS farm;
            CREATE TABLE farm.business_records(organization_id,record_id,record_kind,current_revision_id,
                current_version,original_author_id);
            CREATE TABLE farm.record_revisions(organization_id,record_id,revision_id,revision_no,
                operation,occurred_at,review_requirement,submitted_by);
            CREATE TABLE farm.business_users(user_id,display_name);
            CREATE TABLE farm.record_reviews(organization_id,revision_id,reviewed_at,decision);
            CREATE TABLE farm.production_record_locations(organization_id,revision_id,line_id,unit_id,
                frozen_group_id,direction,count_value,weight_kg,measurement_basis);
            CREATE TABLE farm.production_events(revision_id,event_type,primary_cycle_id,
                observation_unit_id,note,extra_values);
            CREATE TABLE farm.production_units(organization_id,unit_id,name);
            CREATE TABLE farm.management_groups(organization_id,group_id,name);
            CREATE TABLE farm.inventory_line_versions(organization_id,revision_id,line_id,lot_id,
                from_warehouse_id,to_warehouse_id,recipient_group_id,recipient_unit_id,frozen_group_id,quantity_kg,
                return_issue_line_id,return_issue_revision_id,return_allocation_id,return_allocation_revision_id);
            CREATE TABLE farm.inventory_line_keys(line_id,record_id);
            CREATE TABLE farm.material_allocations(organization_id,allocation_id,revision_id,
                source_issue_line_id,source_binding_revision_id,lot_id,to_unit_id);
            CREATE TABLE farm.inventory_documents(revision_id,document_type,note);
            CREATE TABLE farm.record_discrepancies(organization_id,record_id,revision_id,reason_code);
            CREATE TABLE farm.record_media_links(revision_id,asset_id,purpose,position);
            CREATE TABLE farm.reference_calculations(organization_id,revision_id,source_intakes,
                source_context,calculation_snapshots,engine_version);
        """)
        db.execute(
            "INSERT INTO farm.business_records VALUES(?,?,?,?,?,?)", (org, record, kind, current, 2, actor)
        )
        db.executemany(
            "INSERT INTO farm.record_revisions VALUES(?,?,?,?,?,?,?,?)",
            [
                (org, record, rid, n, op, day, "EXEMPT", actor)
                for rid, n, op in [(first, 1, "CREATE"), (current, 2, "CORRECT")]
            ],
        )
        for rev, unit, amount, note in [
            (first, old_unit, "40", "原记录"),
            (current, new_unit, "15", "更正记录"),
        ]:
            if table == "production":
                db.execute(
                    "INSERT INTO farm.production_events VALUES(?,?,?,?,?,?)",
                    (rev, kind, unit, None, note, "{}"),
                )
                db.execute(
                    "INSERT INTO farm.production_record_locations VALUES(?,?,?,?,?,?,?,?,?)",
                    (org, rev, str(uuid4()), unit, None, "OUT", amount, None, "ESTIMATED"),
                )
            else:
                db.execute("INSERT INTO farm.inventory_documents VALUES(?,?,?)", (rev, kind, note))
                lot = str(uuid4())
                source_line = source_revision = allocation_id = allocation_revision = None
                if return_source:
                    source_record, source_revision, source_line = (str(uuid4()) for _ in range(3))
                    group = str(uuid4()) if return_source == "allocation" else None
                    db.execute(
                        "INSERT INTO farm.record_revisions VALUES(?,?,?,?,?,?,?,?)",
                        (org, source_record, source_revision, 1, "CREATE", day, "EXEMPT", actor),
                    )
                    db.execute(
                        "INSERT INTO farm.inventory_documents VALUES(?,?,?)",
                        (source_revision, "ISSUE", "原领料"),
                    )
                    db.execute(
                        "INSERT INTO farm.inventory_line_keys VALUES(?,?)", (source_line, source_record)
                    )
                    db.execute(
                        "INSERT INTO farm.inventory_line_versions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            org,
                            source_revision,
                            source_line,
                            lot,
                            warehouse,
                            None,
                            group,
                            None if group else unit,
                            None,
                            "100",
                            None,
                            None,
                            None,
                            None,
                        ),
                    )
                    if group:
                        allocation_id, allocation_revision = str(uuid4()), str(uuid4())
                        # 真实分料版本有对应不可变作业版本，历史读取需要其发生时刻。
                        db.execute(
                            "INSERT INTO farm.record_revisions VALUES(?,?,?,?,?,?,?,?)",
                            (org, str(uuid4()), allocation_revision, 1, "CREATE", day, "EXEMPT", actor),
                        )
                        db.execute(
                            "INSERT INTO farm.material_allocations VALUES(?,?,?,?,?,?,?)",
                            (
                                org,
                                allocation_id,
                                allocation_revision,
                                source_line,
                                source_revision,
                                lot,
                                unit,
                            ),
                        )
                db.execute(
                    "INSERT INTO farm.inventory_line_versions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        org,
                        rev,
                        str(uuid4()),
                        lot,
                        None if return_source else warehouse,
                        warehouse if return_source else None,
                        None,
                        None if return_source else unit,
                        None,
                        amount,
                        source_line,
                        source_revision,
                        allocation_id,
                        allocation_revision,
                    ),
                )
        db.execute(
            "INSERT INTO farm.record_discrepancies VALUES(?,?,?,?)", (org, record, current, "CURRENT_ONLY")
        )

        class MemoryTx(Tx):
            def permissions(self):
                return self.codes

            def membership(self):
                return {"is_reviewer": False}

            def all(self, sql, params=()):
                return [dict(row) for row in db.execute(sql.replace("%s", "?"), tuple(map(str, params)))]

            def one(self, sql, params=()):
                rows = self.all(sql, params)
                return rows[0] if rows else None

            def resource(self, resource, identifier, *_):
                if (resource, str(identifier)) not in self.allowed:
                    fail()

        tx = MemoryTx(None, actor, org)
        tx.codes = {permission}
        tx.allowed = {("unit", old_unit), ("unit", new_unit), ("warehouse", warehouse)}
        service = FarmService(None, private_storage_root=tmp_path, load_alert_provider_from_environment=False)
        monkeypatch.setattr(service, "context", lambda *args: {"user_id": actor})
        monkeypatch.setattr(service, "run", lambda _actor, _org, read: read(tx))
        client = TestClient(install_farm_routes(FastAPI(), service=service))
        path = f"{PREFIX}/organizations/{org}/records/{record}"
        url = path + "?revision_id=" + first
        result = client.get(url)
        assert result.status_code == 200, result.text
        version = result.json()["data"]
        assert version["is_historical"] and version["revision"] == 1 and version["allowed_actions"] == []
        assert version["current_revision"]["revision_id"] == first
        assert version["payload"]["note"] == "原记录"
        assert version["discrepancies"] == []
        payload = version["payload"]
        assert (payload["count"] if table == "production" else payload["lines"][0]["quantity_kg"]) == "40"
        assert client.get(path).json()["data"]["payload"]["note"] == "更正记录"
        assert client.get(path + "?revision_id=" + str(uuid4())).status_code == 404

        # 报告共享权限不等于源记录权限，且旧记录不随最新范围扩大。
        monkeypatch.setattr(quality_reports, "unit_scope", lambda *args, **kwargs: None)
        row = {
            "unit_ids": [old_unit],
            "payload": {
                "evidence": [
                    {"kind": table.upper(), "source_id": record, "revision_id": first},
                    {"kind": table.upper(), "source_id": record, "revision_id": None},
                ]
            },
        }
        evidence = quality_reports.public_version(tx, row)["evidence"]
        assert evidence[0]["path"] == f"/records/{record}?revision_id={first}"
        assert not evidence[1]["can_open"] and evidence[1]["path"] is None
        tx.allowed.remove(("unit", old_unit))
        assert client.get(path).status_code == 200
        assert client.get(url).status_code == 404
        assert quality_reports.public_version(tx, row)["evidence"][0]["path"] is None
        if return_source:
            tx.allowed.remove(("unit", new_unit))
            assert client.get(path + "?revision_id=" + current).status_code == 404
        tx.allowed.add(("unit", old_unit))
        tx.codes = {"reports.read"}
        assert client.get(url).status_code == 403
