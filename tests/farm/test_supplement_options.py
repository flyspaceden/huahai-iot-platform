"""补苗必要目录复用现有塘授权与签名分页；内存SQL/HTTP，不连业务库。"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_feed_source_options import MemoryTx

from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.permissions import route_permission
from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.service import FarmService


class SupplementTx(MemoryTx):
    def __init__(self):
        super().__init__()
        self.codes = {"production.supplement"}
        self.db.executescript("""
            CREATE TABLE farm.unit_cycles(cycle_id TEXT,organization_id TEXT,unit_id TEXT,station_id TEXT,
                state TEXT,opened_at TEXT,closed_at TEXT,private_balance TEXT);
            CREATE TABLE farm.batch_profiles(batch_id TEXT,organization_id TEXT,
                station_id TEXT,species_id TEXT,private_created_record TEXT);
            CREATE TABLE iot.production_batches(batch_id TEXT,batch_code TEXT,species TEXT,start_date TEXT,
                end_date TEXT,status TEXT,initial_quantity TEXT);
            CREATE TABLE farm.cycle_batch_links(organization_id TEXT,batch_id TEXT,cycle_id TEXT);
        """)
        self.resident, self.cycle = self.batch(self.unit)
        self.completed, self.closed_cycle = self.batch(self.unit, "COMPLETED", "CLOSED")
        self.cancelled, _ = self.batch(self.unit, "CANCELLED", "VOIDED")
        self.hidden, _ = self.batch(self.other_unit)
        self.foreign_org, self.foreign_unit = uuid4(), uuid4()
        self.add(
            "production_units",
            unit_id=self.foreign_unit,
            organization_id=self.foreign_org,
            station_id=self.station,
            group_id=self.group,
            name="另一公司塘",
            unit_type="POND",
            status="ACTIVE",
        )
        self.foreign, _ = self.batch(self.foreign_unit, organization=self.foreign_org)

    def batch(self, unit, status="ACTIVE", state="OPEN", *, station=None, organization=None):
        identity, cycle, org, station = uuid4(), uuid4(), organization or self.org, station or self.station
        self.add(
            "batch_profiles",
            batch_id=identity,
            organization_id=org,
            station_id=station,
            species_id=uuid4(),
            private_created_record="不应泄露",
        )
        self.add(
            "iot.production_batches",
            batch_id=identity,
            batch_code="FARM-" + str(identity),
            species="草鱼",
            start_date="2026-10-01",
            end_date="2026-10-10" if status == "COMPLETED" else None,
            status=status,
            initial_quantity="不应泄露",
        )
        self.add(
            "unit_cycles",
            cycle_id=cycle,
            organization_id=org,
            unit_id=unit,
            station_id=station,
            state=state,
            opened_at="2026-10-01T00:00:00+00:00",
            closed_at=None if state == "OPEN" else "2026-10-10T00:00:00+00:00",
            private_balance="不应泄露",
        )
        self.add("cycle_batch_links", organization_id=org, batch_id=identity, cycle_id=cycle)
        return identity, cycle

    def all(self, query, params=()):
        return super().all(query.replace("::date", ""), params)

    def execute(self, query, params=()):
        return super().execute(query.replace("::date", ""), params)

    def resource(self, kind, identifier):
        if kind != "unit" or str(identifier) not in self.scope:
            raise FarmError("RESOURCE_NOT_FOUND", "无此塘范围", 404)
        row = self.one(
            "SELECT * FROM farm.production_units WHERE organization_id=%s AND unit_id=%s",
            (self.org, identifier),
        )
        if not row:
            raise FarmError("RESOURCE_NOT_FOUND", "无此塘范围", 404)
        return row

    def grant(self, unit):
        self.scope.add(str(unit))
        self.add(
            "member_scopes",
            scope_id=uuid4(),
            organization_id=self.org,
            membership_id=self.member_id,
            unit_id=unit,
            valid_from="2026-01-01T00:00:00+00:00",
            valid_until=None,
        )


@pytest.fixture
def scene():
    tx = SupplementTx()

    class Service:
        context = FarmService.context
        admin_session_cookie_names = ()
        iam_authenticator = None

        def __init__(self):
            self.repository = SimpleNamespace(
                authenticate=lambda _: {
                    "user_id": tx.actor,
                    "organization_id": tx.org,
                    "scope_kind": "COMPANY",
                }
            )

        def run(self, _actor, _org, operation):
            return operation(tx)

    with TestClient(
        install_farm_routes(FastAPI(), service=Service()), headers={"Authorization": "Bearer local"}
    ) as client:
        yield tx, client, f"/api/iot/farm/v1/organizations/{tx.org}/production"
    tx.db.close()


def test_supplement_only_reads_minimum_units_cycles_and_same_station_authorized_batches(scene):
    tx, client, path = scene
    assert route_permission(path + "/supplement-options", "GET") == "production.supplement"
    directory = client.get(path + "/supplement-unit-options").json()["data"]
    assert [row["unit_id"] for row in directory["items"]] == [str(tx.unit)]
    assert set(directory["items"][0]) == {
        "unit_id",
        "name",
        "station_id",
        "station_name",
        "group_id",
        "group_name",
        "unit_type",
        "status",
        "business_timezone",
    }
    result = client.get(path + "/supplement-options", params={"unit_id": str(tx.unit)})
    assert result.status_code == 200, result.text
    data = result.json()["data"]
    assert data["unit_id"] == str(tx.unit) and data["has_more"] is False
    assert {row["batch_id"] for row in data["items"]} == {str(tx.resident), str(tx.completed)}
    assert {row["cycle_id"] for row in data["cycles"]} == {str(tx.cycle), str(tx.closed_cycle)}
    assert all(
        set(row) == {"cycle_id", "unit_id", "station_id", "state", "opened_at", "closed_at"}
        for row in data["cycles"]
    )
    assert all(
        set(row)
        == {
            "batch_id",
            "station_id",
            "species_id",
            "batch_code",
            "species",
            "start_date",
            "end_date",
            "status",
        }
        for row in data["items"]
    )
    assert "不应泄露" not in result.text
    org_path = path.removesuffix("/production")
    for suffix in [
        "/batches",
        f"/units/{tx.unit}/workspace",
        "/production/events",
        "/production/feed-unit-options",
    ]:
        assert client.get(org_path + suffix).status_code == 403
    assert not tx.inserted


def test_supplement_keeps_other_authorized_pond_origins_but_not_cross_base_or_company(scene):
    tx, client, path = scene
    tx.grant(tx.other_unit)
    other_station, other_unit = uuid4(), uuid4()
    tx.add(
        "production_units",
        unit_id=other_unit,
        organization_id=tx.org,
        station_id=other_station,
        group_id=tx.group,
        name="跨基地塘",
        unit_type="POND",
        status="ACTIVE",
    )
    tx.grant(other_unit)
    cross, _ = tx.batch(other_unit, station=other_station)
    data = client.get(path + "/supplement-options", params={"unit_id": str(tx.unit)}).json()["data"]
    assert {row["batch_id"] for row in data["items"]} == {str(tx.resident), str(tx.completed), str(tx.hidden)}
    assert str(cross) not in str(data) and str(tx.foreign) not in str(data)
    assert all(row["unit_id"] == str(tx.unit) for row in data["cycles"])


def test_supplement_rechecks_target_and_action_even_with_production_read(scene):
    tx, client, path = scene
    for identity in [tx.other_unit, tx.foreign_unit, uuid4()]:
        assert client.get(path + "/supplement-options", params={"unit_id": str(identity)}).status_code == 404
    tx.codes = {"production.read"}
    for suffix in ["/supplement-options?unit_id=" + str(tx.unit), "/supplement-unit-options"]:
        assert client.get(path + suffix).status_code == 403


def test_supplement_signed_pagination_complete_and_scoped_to_target_and_current_authority(scene):
    tx, client, path = scene
    tx.grant(tx.other_unit)
    options = path + "/supplement-options"
    first = client.get(options, params={"unit_id": str(tx.unit), "limit": 1}).json()["data"]
    assert first["has_more"] is True and first["next_cursor"]
    seen, cursor = {first["items"][0]["batch_id"]}, first["next_cursor"]
    while cursor:
        response = client.get(options, params={"unit_id": str(tx.unit), "limit": 1, "cursor": cursor})
        assert response.status_code == 200, response.text
        page = response.json()["data"]
        seen.update(row["batch_id"] for row in page["items"])
        cursor = page["next_cursor"]
    assert seen == {str(tx.resident), str(tx.completed), str(tx.hidden)}
    assert (
        client.get(
            options, params={"unit_id": str(tx.other_unit), "limit": 1, "cursor": first["next_cursor"]}
        ).status_code
        == 409
    )
    assert (
        client.get(
            options, params={"unit_id": str(tx.unit), "cursor": first["next_cursor"] + "bad"}
        ).status_code
        == 409
    )
    tx.db.execute("DELETE FROM farm.member_scopes WHERE unit_id=?", (str(tx.other_unit),))
    assert (
        client.get(options, params={"unit_id": str(tx.unit), "cursor": first["next_cursor"]}).status_code
        == 409
    )
