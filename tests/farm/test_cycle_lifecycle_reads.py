"""原读取入口附带轮次审计，逐条使用当前塘范围；仅内存SQLite/ASGI替身。"""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_photo_assignment_options import PhotoOptionsTx

from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.service import FarmService


class AuditReadTx(PhotoOptionsTx):
    def __init__(self):
        super().__init__()
        self.codes = {"production.read"}
        self.record_id, self.first_revision, self.second_revision, self.original_actor = [
            uuid4() for _ in range(4)
        ]
        self.db.executescript("""
            ALTER TABLE farm.unit_cycles ADD COLUMN station_id TEXT;
            ALTER TABLE farm.record_revisions ADD COLUMN record_id TEXT;
            ALTER TABLE farm.record_revisions ADD COLUMN revision_no INTEGER;
            CREATE TABLE farm.reference_calculations(revision_id TEXT,source_intakes TEXT,
                source_context TEXT,calculation_snapshots TEXT);
            CREATE TABLE farm.cycle_lifecycle_events(event_id TEXT,organization_id TEXT,station_id TEXT,
                cycle_id TEXT,trigger_revision_id TEXT,action TEXT,from_state TEXT,to_state TEXT,
                version_before INTEGER,version_after INTEGER,reason_code TEXT,before_context TEXT,
                after_context TEXT,actor_id TEXT,occurred_at TEXT,created_at TEXT);
        """)
        self.db.execute("UPDATE farm.unit_cycles SET station_id=?", (str(self.station),))
        self.add(
            "business_records",
            record_id=self.record_id,
            current_revision_id=self.second_revision,
            organization_id=self.org,
        )
        for no, revision in enumerate([self.first_revision, self.second_revision], 1):
            self.add(
                "record_revisions",
                revision_id=revision,
                record_id=self.record_id,
                revision_no=no,
                organization_id=self.org,
                operation="CORRECT",
                occurred_at="2026-10-28T20:00:00Z",
            )
        self.visible_event = self.event(self.org, self.opened, self.first_revision, "VISIBLE")
        self.hidden_event = self.event(self.org, self.hidden, self.first_revision, "PRIVATE_OTHER_POND")
        self.foreign_event = self.event(
            self.foreign_org, self.foreign, self.first_revision, "PRIVATE_OTHER_COMPANY"
        )

    def event(self, organization, cycle, revision, context):
        identity = uuid4()
        self.add(
            "cycle_lifecycle_events",
            event_id=identity,
            organization_id=organization,
            station_id=self.station,
            cycle_id=cycle,
            trigger_revision_id=revision,
            action="AUTO_VOID",
            from_state="OPEN",
            to_state="VOIDED",
            version_before=1,
            version_after=2,
            reason_code="INITIAL_TRANSFER_SOURCE_REMOVED",
            before_context=json.dumps({"marker": context}),
            after_context="{}",
            actor_id=self.original_actor,
            occurred_at="2026-10-28T20:00:00Z",
            created_at="2026-10-28T20:10:00Z",
        )
        return identity

    def record(self, record_id):
        self.require("production.read")
        self.resource("unit", self.unit)
        if str(record_id) != str(self.record_id):
            raise FarmError("RESOURCE_NOT_FOUND", "记录不存在", 404)
        return {"record_kind": "TRANSFER"}

    def all(self, query, params=()):
        if "FROM farm.cycle_lifecycle_events e" in query:
            first, last = list(params[-2]), list(params[-1])
            query = query.replace(
                "e.cycle_id=ANY(%s::uuid[])", "e.cycle_id IN (" + ",".join(["%s"] * len(first)) + ")"
            )
            query = query.replace(
                "e.trigger_revision_id=ANY(%s::uuid[])",
                "e.trigger_revision_id IN (" + ",".join(["%s"] * len(last)) + ")",
            )
            params = [*params[:-2], *first, *last]
        rows = super().all(query.replace("::jsonb", ""), params)
        for row in rows:
            for key in ["before_context", "after_context"]:
                if key in row:
                    row[key] = json.loads(row[key])
        return rows


@pytest.fixture
def audit_scene():
    tx = AuditReadTx()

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
        install_farm_routes(FastAPI(), service=Service()), headers={"Authorization": "Bearer memory-only"}
    ) as client:
        yield tx, client, f"/api/iot/farm/v1/organizations/{tx.org}"
    tx.db.close()


def test_existing_cycle_read_derives_unit_and_actor_independent_trigger_record_without_leaking_other_pond(
    audit_scene,
):
    tx, client, path = audit_scene
    response = client.get(path + f"/units/{tx.unit}/cycles")
    assert response.status_code == 200, response.text
    cycle = next(row for row in response.json()["data"]["items"] if row["cycle_id"] == str(tx.opened))
    assert cycle["lifecycle_events"][0]["unit_id"] == str(tx.unit)
    assert cycle["lifecycle_events"][0]["trigger_record_id"] == str(tx.record_id)
    assert cycle["lifecycle_events"][0]["actor_id"] == str(tx.original_actor) != str(tx.actor)
    assert "PRIVATE_OTHER" not in response.text


def test_record_revision_audit_filtered_per_current_pond_even_when_record_current_location_is_visible(
    audit_scene,
):
    tx, client, path = audit_scene
    response = client.get(path + f"/records/{tx.record_id}/revisions")
    assert response.status_code == 200, response.text
    items = response.json()["data"]["items"]
    assert items[0]["cycle_lifecycle_events"][0]["event_id"] == str(tx.visible_event)
    assert items[1]["cycle_lifecycle_events"] == [] and "PRIVATE_OTHER" not in response.text
    tx.grant(tx.other_unit)
    response = client.get(path + f"/records/{tx.record_id}/revisions")
    assert response.status_code == 200 and "PRIVATE_OTHER_POND" in response.text
    assert "PRIVATE_OTHER_COMPANY" not in response.text


def test_photo_only_options_remain_exactly_four_fields_and_cannot_read_production_audit(audit_scene):
    tx, client, path = audit_scene
    tx.codes = {"photos.rearchive"}
    assert client.get(path + f"/units/{tx.unit}/cycles").status_code == 403
    assert client.get(path + f"/records/{tx.record_id}/revisions").status_code == 403
    response = client.get(path + "/photo-assignment-options", params={"unit_id": str(tx.unit)})
    assert response.status_code == 200, response.text
    assert all(
        set(row) == {"cycle_id", "opened_at", "closed_at", "state"}
        for row in response.json()["data"]["items"]
    )
    assert "lifecycle" not in response.text and "PRIVATE_OTHER" not in response.text


def test_current_membership_other_company_and_old_target_scope_are_rechecked(audit_scene):
    tx, client, path = audit_scene
    assert client.get(path + f"/units/{tx.other_unit}/cycles").status_code == 404
    foreign = path.replace(str(tx.org), str(tx.foreign_org))
    assert client.get(foreign + f"/units/{tx.foreign_unit}/cycles").status_code == 403
    tx.active = False
    assert client.get(path + f"/units/{tx.unit}/cycles").status_code == 403
