"""照片归档必要选项使用原动作/塘范围及签名分页，不开放生产明细。"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_feed_source_options import MemoryTx

from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.permissions import PERMISSION_CODES, route_permission
from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.service import FarmService


class PhotoOptionsTx(MemoryTx):
    def __init__(self):
        super().__init__()
        self.codes = {"photos.rearchive"}
        self.queries = []
        self.db.executescript("""
            CREATE TABLE farm.unit_cycles(cycle_id TEXT,organization_id TEXT,unit_id TEXT,
                opened_at TEXT,closed_at TEXT,state TEXT,initial_quantity TEXT,batch_id TEXT,
                source_name TEXT,date_issue_codes TEXT);
        """)
        self.opened, self.closed, self.voided = [self.add_cycle(self.unit, state) for state in
                                                ["OPEN", "CLOSED", "VOIDED"]]
        self.hidden = self.add_cycle(self.other_unit)
        self.foreign_org, self.foreign_unit = uuid4(), uuid4()
        self.add("production_units", unit_id=self.foreign_unit, organization_id=self.foreign_org,
                 station_id=self.station, group_id=self.group, name="另一公司塘", unit_type="POND",
                 status="ACTIVE")
        self.foreign = self.add_cycle(self.foreign_unit, organization=self.foreign_org)

    def add_cycle(self, unit, state="OPEN", organization=None):
        identity = uuid4()
        self.add("unit_cycles", cycle_id=identity, organization_id=organization or self.org, unit_id=unit,
                 opened_at="2026-10-01T00:00:00+00:00",
                 closed_at=None if state == "OPEN" else "2026-10-10T00:00:00+00:00", state=state,
                 initial_quantity="不应泄露的存量", batch_id=str(uuid4()), source_name="不应泄露的来源",
                 date_issue_codes="不应泄露的生产差异")
        return identity

    def resource(self, kind, identity, lock=False):
        self.resources.append((kind, str(identity), lock))
        if kind != "unit" or str(identity) not in self.scope:
            raise FarmError("RESOURCE_NOT_FOUND", "不在可操作塘范围", 404)
        row = self.one("SELECT * FROM farm.production_units WHERE organization_id=%s AND unit_id=%s",
                       (self.org, identity))
        if not row:
            raise FarmError("RESOURCE_NOT_FOUND", "塘不属于当前公司", 404)
        return row

    def all(self, query, params=()):
        self.queries.append((query, params))
        return super().all(query, params)

    def grant(self, unit):
        self.scope.add(str(unit))
        self.add("member_scopes", scope_id=uuid4(), organization_id=self.org, membership_id=self.member_id,
                 unit_id=unit, valid_from="2026-01-01T00:00:00+00:00", valid_until=None)


@pytest.fixture
def scene():
    tx = PhotoOptionsTx()

    class Service:
        context = FarmService.context
        admin_session_cookie_names = ()
        iam_authenticator = None

        def __init__(self):
            self.repository = SimpleNamespace(authenticate=lambda _: {
                "user_id": tx.actor, "organization_id": tx.org, "scope_kind": "COMPANY"})

        def run(self, _actor, _org, operation):
            return operation(tx)

    with TestClient(install_farm_routes(FastAPI(), service=Service()),
                    headers={"Authorization": "Bearer local"}) as client:
        yield tx, client, f"/api/iot/farm/v1/organizations/{tx.org}"
    tx.db.close()


def test_archive_action_without_production_read_gets_only_four_option_fields(scene):
    tx, client, path = scene
    endpoint = path + "/photo-assignment-options"
    assert route_permission(endpoint, "GET") == "photos.rearchive"
    response = client.get(endpoint, params={"unit_id": str(tx.unit)})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert {row["cycle_id"] for row in data["items"]} == {str(tx.opened), str(tx.closed), str(tx.voided)}
    assert all(set(row) == {"cycle_id", "opened_at", "closed_at", "state"} for row in data["items"])
    assert data["has_more"] is False and data["next_cursor"] is None
    assert "不应泄露" not in response.text and str(tx.hidden) not in response.text
    assert "photo-assignment-options" not in PERMISSION_CODES
    assert tx.codes == {"photos.rearchive"} and not tx.inserted
    assert tx.resources == [("unit", str(tx.unit), True)]
    assert any("SELECT cycle_id,opened_at,closed_at,state" in query for query, _ in tx.queries)
    for route in [f"/units/{tx.unit}/cycles", f"/units/{tx.unit}/workspace", "/production/events"]:
        assert client.get(path + route).status_code == 403


@pytest.mark.parametrize("grants", [{"production.read"}, {"photos.correct"}, {"photos.read"}, set()])
def test_action_permission_is_independent_and_required_each_page(scene, grants):
    tx, client, path = scene
    tx.codes = grants
    response = client.get(path + "/photo-assignment-options", params={"unit_id": str(tx.unit)})
    assert response.status_code == 403
    assert not any("FROM farm.unit_cycles" in query for query, _ in tx.queries)


def test_other_company_and_out_of_scope_ponds_never_open_cycle_options(scene):
    tx, client, path = scene
    tx.scope.add(str(tx.foreign_unit))
    for identity in [tx.other_unit, tx.foreign_unit, uuid4()]:
        response = client.get(path + "/photo-assignment-options", params={"unit_id": str(identity)})
        assert response.status_code == 404
    foreign_path = path.replace(str(tx.org), str(tx.foreign_org))
    assert client.get(foreign_path + "/photo-assignment-options",
                      params={"unit_id": str(tx.foreign_unit)}).status_code == 403
    assert not any("FROM farm.unit_cycles" in query for query, _ in tx.queries)


def test_expired_membership_is_rechecked_before_option_query(scene):
    tx, client, path = scene
    tx.active = False
    assert client.get(path + "/photo-assignment-options",
                      params={"unit_id": str(tx.unit)}).status_code == 403
    assert tx.resources == []


def test_signed_pages_are_complete_and_bound_to_target_actor_and_current_scope(scene):
    tx, client, path = scene
    tx.grant(tx.other_unit)
    endpoint = path + "/photo-assignment-options"
    first = client.get(endpoint, params={"unit_id": str(tx.unit), "limit": 1}).json()["data"]
    assert first["has_more"] is True and first["next_cursor"]
    identities, cursor = [first["items"][0]["cycle_id"]], first["next_cursor"]
    while cursor:
        response = client.get(endpoint, params={"unit_id": str(tx.unit), "limit": 1, "cursor": cursor})
        assert response.status_code == 200, response.text
        page = response.json()["data"]
        identities.extend(row["cycle_id"] for row in page["items"])
        cursor = page["next_cursor"]
    assert identities == sorted([str(tx.opened), str(tx.closed), str(tx.voided)])
    cursor = first["next_cursor"]
    for identifier in [tx.other_unit]:
        response = client.get(endpoint, params={"unit_id": str(identifier), "limit": 1, "cursor": cursor})
        assert response.status_code == 409 and response.json()["error"]["reason_code"] == "CURSOR_INVALID"
    assert client.get(endpoint, params={"unit_id": str(tx.unit), "cursor": cursor + "x"}).status_code == 409
    original_actor = tx.actor
    tx.actor = uuid4()
    assert client.get(endpoint, params={"unit_id": str(tx.unit), "cursor": cursor}).status_code == 409
    tx.actor = original_actor
    tx.grant(uuid4())
    assert client.get(endpoint, params={"unit_id": str(tx.unit), "cursor": cursor}).status_code == 409
    tx.codes = set()
    assert client.get(endpoint, params={"unit_id": str(tx.unit), "cursor": cursor}).status_code == 403


def test_corrupt_projection_does_not_return_private_or_incomplete_options(scene, monkeypatch):
    tx, client, path = scene
    for row in [{"cycle_id": str(tx.opened), "opened_at": "2026-10-01", "closed_at": None,
                 "state": "OPEN", "private_balance": "不得泄露"},
                {"cycle_id": str(tx.opened), "opened_at": None, "closed_at": None, "state": "OPEN"}]:
        monkeypatch.setattr(tx, "page", lambda *_args, projection=row, **_kwargs: [projection])
        response = client.get(path + "/photo-assignment-options", params={"unit_id": str(tx.unit)})
        assert response.status_code == 503 and "不得泄露" not in response.text


def test_target_is_required_and_empty_authorized_pond_is_a_complete_empty_page(scene):
    tx, client, path = scene
    assert client.get(path + "/photo-assignment-options").status_code == 422
    assert client.get(path + "/photo-assignment-options", params={"unit_id": "not-uuid"}).status_code == 422
    tx.db.execute("DELETE FROM farm.unit_cycles WHERE unit_id=?", (str(tx.unit),))
    response = client.get(path + "/photo-assignment-options", params={"unit_id": str(tx.unit)})
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["items"] == [] and data["has_more"] is False and data["next_cursor"] is None
