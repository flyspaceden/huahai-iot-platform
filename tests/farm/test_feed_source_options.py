"""操作所需最小来源：内存SQL执行及真实HTTP/签名分页，不连接业务数据库。"""

import re
import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_farm import models as m
from huahai_iot_farm import warehouse
from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.permissions import route_permission
from huahai_iot_farm.repository import FarmError, Tx
from huahai_iot_farm.service import FarmService


class MemoryTx:
    pagination_state = Tx.pagination_state
    finish_page = Tx.finish_page
    scope_sql = Tx.scope_sql
    _member_scope_sql = Tx._member_scope_sql
    page = Tx.page

    def __init__(self):
        self.org, self.actor, self.member_id = uuid4(), uuid4(), uuid4()
        self.unit, self.other_unit = uuid4(), uuid4()
        self.group, self.lot, self.product, self.station = uuid4(), uuid4(), uuid4(), uuid4()
        self.scope = {str(self.unit)}
        self.codes, self.active = {"production.feed"}, True
        self.resources, self.inserted = [], []
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("ATTACH DATABASE ':memory:' AS farm")
        self.db.execute("ATTACH DATABASE ':memory:' AS iot")
        self.db.create_function("now", 0, lambda: "2026-10-24T00:00:00+00:00")
        self.db.executescript("""
            CREATE TABLE farm.inventory_line_versions(revision_id TEXT,line_id TEXT,organization_id TEXT,
                lot_id TEXT,quantity_kg TEXT,from_warehouse_id TEXT,
                recipient_group_id TEXT,recipient_unit_id TEXT);
            CREATE TABLE farm.inventory_documents(revision_id TEXT,organization_id TEXT,document_type TEXT);
            CREATE TABLE farm.business_records(record_id TEXT,current_revision_id TEXT,organization_id TEXT);
            CREATE TABLE farm.record_revisions(revision_id TEXT,organization_id TEXT,
                operation TEXT,occurred_at TEXT);
            CREATE TABLE farm.inventory_line_keys(line_id TEXT,record_id TEXT);
            CREATE TABLE farm.material_allocations(revision_id TEXT,allocation_id TEXT,organization_id TEXT,
                source_issue_line_id TEXT,source_binding_revision_id TEXT,from_group_id TEXT,to_unit_id TEXT,
                lot_id TEXT,quantity_kg TEXT);
            CREATE TABLE farm.feed_lots(lot_id TEXT,organization_id TEXT,product_id TEXT,lot_number TEXT);
            CREATE TABLE farm.feed_products(product_id TEXT,organization_id TEXT,name TEXT,brand TEXT);
            CREATE TABLE farm.member_scopes(scope_id TEXT,organization_id TEXT,membership_id TEXT,
                valid_from TEXT,valid_until TEXT,unit_id TEXT,group_id TEXT,station_id TEXT);
            CREATE TABLE farm.production_units(unit_id TEXT,organization_id TEXT,station_id TEXT,
                group_id TEXT,name TEXT,unit_type TEXT,status TEXT);
            CREATE TABLE farm.management_groups(group_id TEXT,organization_id TEXT,station_id TEXT,name TEXT);
            CREATE TABLE iot.stations(station_id TEXT,organization_id TEXT,name TEXT);
            CREATE TABLE iot.organizations(organization_id TEXT,name TEXT);
            CREATE TABLE farm.site_settings(station_id TEXT,organization_id TEXT,business_timezone TEXT);
        """)
        self.add(
            "feed_lots",
            lot_id=self.lot,
            organization_id=self.org,
            product_id=self.product,
            lot_number="十月批号",
        )
        self.add(
            "feed_products", product_id=self.product, organization_id=self.org, name="育成饲料", brand="青禾"
        )
        self.add(
            "member_scopes",
            scope_id=uuid4(),
            organization_id=self.org,
            membership_id=self.member_id,
            unit_id=self.unit,
            valid_from="2026-01-01T00:00:00+00:00",
            valid_until=None,
        )
        self.add("iot.stations", station_id=self.station, organization_id=self.org, name="海湾基地")
        self.add("iot.organizations", organization_id=self.org, name="仅投喂权限公司")
        self.add(
            "management_groups",
            group_id=self.group,
            station_id=self.station,
            organization_id=self.org,
            name="一组",
        )
        self.add(
            "production_units",
            unit_id=self.unit,
            organization_id=self.org,
            station_id=self.station,
            group_id=self.group,
            name="1号塘",
            unit_type="POND",
            status="ACTIVE",
        )
        self.add(
            "production_units",
            unit_id=self.other_unit,
            organization_id=self.org,
            station_id=self.station,
            group_id=self.group,
            name="2号塘",
            unit_type="POND",
            status="ACTIVE",
        )

    def all(self, query, params=()):
        # 仅替换SQLite不支持的绑定语法；来源过滤及联接SQL按实际实现执行。
        if "FROM farm.site_settings" in query:
            assert params == (self.org, [])
            return []
        query = re.sub(r"::(?:uuid|timestamptz|text)", "", query).replace("%s", "?")
        return [
            dict(row)
            for row in self.db.execute(query, [str(p) if isinstance(p, UUID) else p for p in params])
        ]

    def one(self, query, params=()):
        rows = self.all(query, params)
        if rows and rows[0].get("source_occurred_at"):
            rows[0]["source_occurred_at"] = datetime.fromisoformat(rows[0]["source_occurred_at"])
        return rows[0] if rows else None

    def execute(self, query, params=()):
        query = re.sub(r"::(?:uuid|timestamptz|text)", "", query).replace("%s", "?")
        result = self.db.execute(query, [str(p) if isinstance(p, UUID) else p for p in params])
        return SimpleNamespace(description=[SimpleNamespace(name=column[0]) for column in result.description])

    def add(self, table, **values):
        self.db.execute(
            "INSERT INTO "
            + (table if "." in table else "farm." + table)
            + " ("
            + ",".join(values)
            + ") VALUES ("
            + ",".join("?" for _ in values)
            + ")",
            [str(value) if isinstance(value, UUID) else value for value in values.values()],
        )

    def membership(self):
        if not self.active:
            raise FarmError("SCOPE_FORBIDDEN", "成员已离开", 403)
        return {
            "membership_id": self.member_id,
            "version": 1,
            "status": "ACTIVE",
            "scope_mode": "SCOPED",
            "role_code": "FARMER",
            "is_reviewer": False,
        }

    def permissions(self):
        return self.codes

    def is_company_permission_owner(self):
        return False

    def require(self, permission):
        if permission not in self.codes:
            raise FarmError("SCOPE_FORBIDDEN", "无动作权限", 403)

    def resource(self, kind, identifier):
        self.resources.append((kind, str(identifier)))
        if kind != "unit" or str(identifier) not in self.scope:
            raise FarmError("RESOURCE_NOT_FOUND", "无此塘范围", 404)
        return {"unit_id": identifier, "organization_id": self.org}

    def insert(self, table, values):
        self.inserted.append((table, values))
        return values

    def revision(
        self,
        revision,
        record,
        operation="CREATE",
        when="2026-10-23T01:00:00+00:00",
        current=True,
        organization=None,
    ):
        org = organization or self.org
        self.add(
            "record_revisions",
            revision_id=revision,
            organization_id=org,
            operation=operation,
            occurred_at=when,
        )
        if current:
            self.add("business_records", record_id=record, current_revision_id=revision, organization_id=org)

    def issue(self, *, unit=None, group=None, current=True, operation="CREATE", organization=None, line=None):
        line, revision, record = line or uuid4(), uuid4(), uuid4()
        org = organization or self.org
        self.revision(revision, record, operation=operation, current=current, organization=org)
        self.add("inventory_documents", revision_id=revision, organization_id=org, document_type="ISSUE")
        self.add("inventory_line_keys", line_id=line, record_id=record)
        self.add(
            "inventory_line_versions",
            revision_id=revision,
            line_id=line,
            organization_id=org,
            lot_id=self.lot,
            quantity_kg="100.000",
            from_warehouse_id=uuid4(),
            recipient_group_id=group,
            recipient_unit_id=unit,
        )
        return line, revision

    def allocation(
        self,
        issue,
        *,
        unit=None,
        current=True,
        operation="CREATE",
        lot=None,
        identity=None,
        organization=None,
    ):
        allocation, revision = identity or uuid4(), uuid4()
        org = organization or self.org
        self.revision(revision, allocation, operation=operation, current=current, organization=org)
        self.add(
            "material_allocations",
            revision_id=revision,
            allocation_id=allocation,
            organization_id=org,
            source_issue_line_id=issue[0],
            source_binding_revision_id=issue[1],
            from_group_id=self.group,
            to_unit_id=unit or self.unit,
            lot_id=lot or self.lot,
            quantity_kg="25.125",
        )
        return allocation, revision


@pytest.fixture
def scene():
    tx = MemoryTx()

    class Service:
        context = FarmService.context
        admin_session_cookie_names = ()
        iam_authenticator = None

        def __init__(self):
            self.repository = SimpleNamespace(
                authenticate=lambda _token: {
                    "user_id": tx.actor,
                    "organization_id": tx.org,
                    "scope_kind": "COMPANY",
                }
            )

        def run(self, _actor, _org, operation):
            return operation(tx)

    client = TestClient(
        install_farm_routes(FastAPI(), service=Service()), headers={"Authorization": "Bearer local"}
    )
    path = f"/api/iot/farm/v1/organizations/{tx.org}/production/feed-sources"
    yield tx, client, path
    client.close()
    tx.db.close()


def read(scene, **query):
    tx, client, path = scene
    return client.get(path, params={"unit_id": str(tx.unit), **query})


def test_action_permission_does_not_grant_inventory_or_any_write(scene):
    tx, client, path = scene
    assert route_permission(path, "GET") == "production.feed"
    assert read(scene).status_code == 200
    assert {"inventory.read", "inventory.purchase", "inventory.return"}.isdisjoint(tx.codes)
    assert client.post(path, json={"unit_id": str(tx.unit)}).status_code == 405
    tx.codes.clear()
    assert read(scene).status_code == 403
    tx.codes = {"inventory.read"}
    assert read(scene).status_code == 403


def test_company_membership_and_unit_scope_are_rechecked(scene):
    tx, client, path = scene
    assert read(scene, unit_id=tx.other_unit).status_code == 404
    assert (
        client.get(path.replace(str(tx.org), str(uuid4())), params={"unit_id": str(tx.unit)}).status_code
        == 403
    )
    tx.active = False
    assert read(scene).status_code == 403
    assert client.get(path).status_code == 422
    assert read(scene, unit_id="not-a-unit").status_code == 422


def test_current_direct_and_allocated_sources_only_no_warehouse_or_other_pond_disclosure(scene):
    tx, _, _ = scene
    direct = tx.issue(unit=tx.unit)
    tx.issue(unit=tx.other_unit)
    tx.issue(unit=tx.unit, current=False)
    tx.issue(unit=tx.unit, operation="VOID")
    tx.issue(unit=tx.unit, organization=uuid4())
    grouped = tx.issue(group=tx.group)
    allocated = tx.allocation(grouped)
    tx.allocation(grouped, unit=tx.other_unit)
    tx.allocation(grouped, current=False)
    tx.allocation(grouped, operation="VOID")
    tx.allocation(grouped, lot=uuid4())
    result = read(scene)
    assert result.status_code == 200, result.text
    data = result.json()["data"]
    assert data["unit_id"] == str(tx.unit) and data["has_more"] is False
    assert {(r["source_kind"], r["source_id"]) for r in data["items"]} == {
        ("ISSUE", str(direct[0])),
        ("ALLOCATION", str(allocated[0])),
    }
    required = {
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
    }
    for row in data["items"]:
        assert set(row) == required
        assert row["feed_name"] == "育成饲料" and row["brand"] == "青禾" and row["lot_number"] == "十月批号"
        assert row["occurred_at"] == "2026-10-23T01:00:00+00:00"
    assert all(kind == "unit" for kind, _ in tx.resources), "仅塘范围不得反向要求管理组或仓库权限"


def test_allocation_preserves_historical_issue_binding_and_can_be_used_by_existing_write_logic(scene):
    tx, _, _ = scene
    old = tx.issue(group=tx.group, current=False)
    allocated = tx.allocation(old)
    tx.issue(group=tx.group, line=old[0])
    row = read(scene).json()["data"]["items"][0]
    assert row["source_binding_revision_id"] == str(old[1])
    assert row["allocation_id"] == str(allocated[0]) and row["allocation_revision_id"] == str(allocated[1])
    body = m.ProductionEvent(
        client_command_id=uuid4(),
        event_type="FEED",
        unit_id=tx.unit,
        occurred_at=datetime.now(UTC),
        feeds=[
            {
                key: row[key]
                for key in (
                    "issue_line_id",
                    "source_binding_revision_id",
                    "allocation_id",
                    "allocation_revision_id",
                    "lot_id",
                )
            }
            | {"quantity_kg": "2.125"}
        ],
    )
    warehouse.add_uses(tx, body, {"unit_id": str(tx.unit)}, {"revision_id": uuid4()})
    assert tx.inserted[0][1]["source_binding_revision_id"] == old[1]
    assert tx.inserted[0][1]["allocation_revision_id"] == allocated[1]
    assert all(kind == "unit" for kind, _ in tx.resources)


def test_signed_pagination_keeps_same_time_cross_table_ids_and_rejects_other_scope_or_tampering(scene):
    tx, _, _ = scene
    direct = tx.issue(unit=tx.unit)
    grouped = tx.issue(group=tx.group)
    tx.allocation(grouped, identity=direct[0])
    first = read(scene, limit=1).json()["data"]
    assert first["has_more"] is True and first["next_cursor"]
    second = read(scene, limit=1, cursor=first["next_cursor"]).json()["data"]
    assert second["has_more"] is False
    assert first["items"][0]["source_id"] == second["items"][0]["source_id"]
    assert first["items"][0]["source_kind"] != second["items"][0]["source_kind"]
    tx.scope.add(str(tx.other_unit))
    assert read(scene, unit_id=tx.other_unit, cursor=first["next_cursor"]).status_code == 409
    assert read(scene, cursor=first["next_cursor"] + "x").status_code == 409
    assert read(scene, limit=201).status_code == 422
    assert read(scene, limit=0).status_code == 422


def test_missing_required_projection_is_an_error_instead_of_partial_options(scene):
    tx, _, _ = scene
    original = tx.all
    tx.all = lambda sql, params=(): (
        [{"issue_line_id": str(uuid4())}]
        if sql.startswith("SELECT * FROM (WITH sources")
        else original(sql, params)
    )
    result = read(scene)
    assert result.status_code == 503 and result.json()["error"]["reason_code"] == "RESPONSE_INVALID"


def test_feed_only_bootstrap_has_no_units_but_operation_options_enable_authorized_feeding(scene):
    tx, client, path = scene
    tx.issue(unit=tx.unit)
    service = SimpleNamespace(
        iot_reader=None, counting_provider=None, catalog=lambda *_: pytest.fail("纯投喂权限不能读取通用目录")
    )
    bootstrap = FarmService.bootstrap(service, tx)
    assert bootstrap["units"] == [] and bootstrap["feed_lots"] == [] and bootstrap["warehouses"] == []
    options = client.get(path.replace("feed-sources", "feed-unit-options"))
    assert options.status_code == 200, options.text
    data = options.json()["data"]
    assert data["has_more"] is False and data["next_cursor"] is None
    assert data["items"] == [
        {
            "unit_id": str(tx.unit),
            "name": "1号塘",
            "station_id": str(tx.station),
            "station_name": "海湾基地",
            "group_id": str(tx.group),
            "group_name": "一组",
            "unit_type": "POND",
            "status": "ACTIVE",
            "business_timezone": None,
        }
    ]
    sources = read(scene, unit_id=data["items"][0]["unit_id"])
    assert sources.status_code == 200 and len(sources.json()["data"]["items"]) == 1
    assert tx.codes == {"production.feed"}
    tx.add("site_settings", station_id=tx.station, organization_id=tx.org, business_timezone="Asia/Shanghai")
    configured = client.get(path.replace("feed-sources", "feed-unit-options")).json()["data"]["items"]
    assert configured[0]["business_timezone"] == "Asia/Shanghai"


def test_unit_options_require_feed_current_company_membership_and_current_scope(scene):
    tx, client, path = scene
    options_path = path.replace("feed-sources", "feed-unit-options")
    assert route_permission(options_path, "GET") == "production.feed"
    tx.codes = {"production.read", "structure.unit.read"}
    assert client.get(options_path).status_code == 403
    tx.codes = {"production.feed"}
    assert client.get(options_path.replace(str(tx.org), str(uuid4()))).status_code == 403
    tx.active = False
    assert client.get(options_path).status_code == 403
    tx.active = True
    tx.db.execute("DELETE FROM farm.member_scopes")
    assert client.get(options_path).json()["data"]["items"] == []
    assert client.post(options_path, json={}).status_code == 405


def test_unit_options_complete_signed_pagination_and_scope_change_invalidates_cursor(scene):
    tx, client, path = scene
    options_path = path.replace("feed-sources", "feed-unit-options")
    tx.add(
        "member_scopes",
        scope_id=uuid4(),
        organization_id=tx.org,
        membership_id=tx.member_id,
        unit_id=tx.other_unit,
        valid_from="2026-01-01T00:00:00+00:00",
        valid_until=None,
    )
    first = client.get(options_path, params={"limit": 1}).json()["data"]
    assert first["has_more"] is True and first["next_cursor"]
    second = client.get(options_path, params={"limit": 1, "cursor": first["next_cursor"]}).json()["data"]
    assert second["has_more"] is False
    assert {first["items"][0]["unit_id"], second["items"][0]["unit_id"]} == {str(tx.unit), str(tx.other_unit)}
    tx.db.execute("DELETE FROM farm.member_scopes WHERE unit_id=?", (str(tx.other_unit),))
    response = client.get(options_path, params={"limit": 1, "cursor": first["next_cursor"]})
    assert response.status_code == 409 and response.json()["error"]["reason_code"] == "CURSOR_INVALID"
