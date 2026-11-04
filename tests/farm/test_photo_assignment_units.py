"""照片归档单位目录冷启动可读必要路径；普通结构/生产资料仍独立授权。"""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_feed_source_options import MemoryTx

from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.permissions import route_permission
from huahai_iot_farm.service import FarmService

FIELDS = {"unit_id", "code", "name", "station_id", "station_name", "group_id", "group_name",
          "unit_type", "status", "business_timezone"}


class UnitOptionsTx(MemoryTx):
    def __init__(self):
        super().__init__()
        self.codes = {"photos.rearchive"}
        self.queries = []
        self.db.executescript("""
            ALTER TABLE farm.production_units ADD COLUMN code TEXT;
            ALTER TABLE farm.production_units ADD COLUMN private_geometry TEXT;
            ALTER TABLE farm.production_units ADD COLUMN private_quantity TEXT;
        """)
        self.db.execute("UPDATE farm.production_units SET code='0034',private_geometry='禁止泄露范围',"
                        "private_quantity='禁止泄露存量' WHERE unit_id=?", (str(self.unit),))
        self.coop, self.field = uuid4(), uuid4()
        self.add("production_units", unit_id=self.coop, organization_id=self.org, station_id=self.station,
                 group_id=self.group, name="旧鸡舍", code=None, unit_type="COOP", status="INACTIVE",
                 private_geometry="禁止泄露范围", private_quantity="禁止泄露存量")
        self.second_station, self.second_group = uuid4(), uuid4()
        self.add("iot.stations", station_id=self.second_station, organization_id=self.org, name="第二基地")
        self.add("management_groups", group_id=self.second_group, station_id=self.second_station,
                 organization_id=self.org, name="二组")
        self.add("site_settings", station_id=self.second_station, organization_id=self.org,
                 business_timezone="Asia/Shanghai")
        self.add("production_units", unit_id=self.field, organization_id=self.org,
                 station_id=self.second_station, group_id=self.second_group, name="一号田", code="",
                 unit_type="FIELD", status="ACTIVE", private_geometry="禁止泄露范围",
                 private_quantity="禁止泄露存量")
        self.grant(self.coop)
        self.grant(self.field)
        self.foreign_org, self.foreign_station, self.foreign_group, self.foreign_unit = (
            uuid4() for _ in range(4)
        )
        self.add("iot.stations", station_id=self.foreign_station, organization_id=self.foreign_org,
                 name="另一公司基地")
        self.add("management_groups", group_id=self.foreign_group, station_id=self.foreign_station,
                 organization_id=self.foreign_org, name="另一公司管理组")
        self.add("production_units", unit_id=self.foreign_unit, organization_id=self.foreign_org,
                 station_id=self.foreign_station, group_id=self.foreign_group, name="另一公司塘",
                 code="0034", unit_type="POND", status="ACTIVE")
        self.grant(self.foreign_unit)

    def grant(self, unit):
        self.scope.add(str(unit))
        self.add("member_scopes", scope_id=uuid4(), organization_id=self.org, membership_id=self.member_id,
                 unit_id=unit, valid_from="2026-01-01T00:00:00+00:00", valid_until=None)

    def converted(self, query, params):
        query = query.replace("=ANY(%s::uuid[])", " IN(SELECT value FROM json_each(%s))")
        return query, [json.dumps([str(value) for value in item]) if isinstance(item, list) else item
                       for item in params]

    def all(self, query, params=()):
        self.queries.append((query, params))
        if "FROM farm.site_settings" in query and params == (self.org, []):
            return super().all(query, params)
        return super().all(*self.converted(query, params))

    def execute(self, query, params=()):
        return super().execute(*self.converted(query, params))


@pytest.fixture
def scene():
    tx = UnitOptionsTx()

    class Service:
        context = FarmService.context
        bootstrap = FarmService.bootstrap
        admin_session_cookie_names = ()
        iam_authenticator = None
        iot_reader = None
        counting_provider = None

        def __init__(self):
            self.repository = SimpleNamespace(authenticate=lambda _: {
                "user_id": tx.actor, "organization_id": tx.org, "scope_kind": "COMPANY"})

        def run(self, _actor, _org, operation):
            return operation(tx)

    with TestClient(install_farm_routes(FastAPI(), service=Service()),
                    headers={"Authorization": "Bearer local"}) as client:
        yield tx, client, f"/api/iot/farm/v1/organizations/{tx.org}"
    tx.db.close()


def test_archive_only_cold_directory_preserves_path_codes_unknown_zone_and_nonpond_units(scene):
    tx, client, path = scene
    assert tx.codes == {"photos.rearchive"}
    response = client.get(path + "/photo-assignment-units")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    rows = {row["unit_id"]: row for row in data["items"]}
    assert set(rows) == {str(tx.unit), str(tx.coop), str(tx.field)}
    assert all(set(row) == FIELDS for row in rows.values())
    assert rows[str(tx.unit)]["code"] == "0034"
    assert rows[str(tx.unit)]["business_timezone"] is None
    assert rows[str(tx.coop)]["code"] is None
    assert rows[str(tx.coop)]["unit_type"] == "COOP" and rows[str(tx.coop)]["status"] == "INACTIVE"
    assert rows[str(tx.field)]["code"] == "" and rows[str(tx.field)]["unit_type"] == "FIELD"
    assert rows[str(tx.field)]["business_timezone"] == "Asia/Shanghai"
    assert rows[str(tx.field)]["station_name"] == "第二基地" and rows[str(tx.field)]["group_name"] == "二组"
    assert "禁止泄露" not in response.text and "另一公司" not in response.text
    assert str(tx.other_unit) not in rows and not tx.inserted
    assert route_permission(path + "/photo-assignment-units", "GET") == "photos.rearchive"
    bootstrap = client.get(path + "/bootstrap")
    assert bootstrap.status_code == 200 and bootstrap.json()["data"]["units"] == []
    for endpoint in ["/units", "/stations", "/groups", f"/units/{tx.unit}/cycles", "/production/events"]:
        assert client.get(path + endpoint).status_code == 403


@pytest.mark.parametrize("permissions", [
    set(), {"structure.unit.read"}, {"photos.read"}, {"production.read"},
])
def test_ordinary_read_permissions_do_not_replace_archive_action(scene, permissions):
    tx, client, path = scene
    tx.codes = permissions
    assert client.get(path + "/photo-assignment-units").status_code == 403
    assert not any("FROM farm.production_units u" in query for query, _ in tx.queries)


def test_current_iam_station_limit_intersects_company_and_unit_authority(scene):
    tx, client, path = scene
    tx.iam_stations = [str(tx.station)]
    result = client.get(path + "/photo-assignment-units")
    assert result.status_code == 200, result.text
    assert {row["unit_id"] for row in result.json()["data"]["items"]} == {str(tx.unit), str(tx.coop)}
    tx.iam_stations = []
    result = client.get(path + "/photo-assignment-units")
    assert result.status_code == 200 and result.json()["data"]["items"] == []
    foreign_path = path.replace(str(tx.org), str(tx.foreign_org))
    assert client.get(foreign_path + "/photo-assignment-units").status_code == 403


def test_all_signed_pages_are_required_and_recheck_action_scope_actor_and_membership(scene):
    tx, client, path = scene
    endpoint = path + "/photo-assignment-units"
    first = client.get(endpoint, params={"limit": 1}).json()["data"]
    assert first["has_more"] is True and first["next_cursor"]
    seen, cursor = [first["items"][0]["unit_id"]], first["next_cursor"]
    while cursor:
        response = client.get(endpoint, params={"limit": 1, "cursor": cursor})
        assert response.status_code == 200, response.text
        page = response.json()["data"]
        seen.extend(row["unit_id"] for row in page["items"])
        cursor = page["next_cursor"]
    assert seen == sorted([str(tx.unit), str(tx.coop), str(tx.field)])
    cursor = first["next_cursor"]
    assert client.get(endpoint, params={"cursor": cursor + "x"}).status_code == 409
    original_actor = tx.actor
    tx.actor = uuid4()
    assert client.get(endpoint, params={"cursor": cursor}).status_code == 409
    tx.actor = original_actor
    tx.iam_stations = [str(tx.station)]
    assert client.get(endpoint, params={"cursor": cursor}).status_code == 409
    del tx.iam_stations
    tx.grant(uuid4())
    assert client.get(endpoint, params={"cursor": cursor}).status_code == 409
    tx.codes = set()
    assert client.get(endpoint, params={"cursor": cursor}).status_code == 403
    tx.codes = {"photos.rearchive"}
    tx.active = False
    assert client.get(endpoint, params={"cursor": cursor}).status_code == 403


def test_projection_failures_are_errors_not_complete_empty_lists(scene, monkeypatch):
    tx, client, path = scene
    valid = {"unit_id": str(tx.unit), "code": None, "name": "塘", "station_id": str(tx.station),
             "station_name": "基地", "group_id": str(tx.group), "group_name": "组", "unit_type": "POND",
             "status": "ACTIVE", "business_timezone": None}
    for invalid in [{**valid, "private_quantity": "禁止泄露"}, {**valid, "station_name": None},
                    {key: value for key, value in valid.items() if key != "business_timezone"}]:
        monkeypatch.setattr(tx, "page", lambda *_args, projection=invalid, **_kwargs: [projection])
        response = client.get(path + "/photo-assignment-units")
        assert response.status_code == 503 and "禁止泄露" not in response.text


def test_empty_authorized_scope_is_a_complete_empty_page(scene):
    tx, client, path = scene
    tx.db.execute("DELETE FROM farm.member_scopes")
    response = client.get(path + "/photo-assignment-units")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data == {"items": [], "has_more": False, "next_cursor": None}
