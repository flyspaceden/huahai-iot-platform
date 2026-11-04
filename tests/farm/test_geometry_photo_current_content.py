"""Pure real-route callback + fake transaction. No DB/network/storage/providers."""
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4
from fastapi import FastAPI
from fastapi.testclient import TestClient
from huahai_iot_farm import media, models
from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.repository import effective_photo
import pytest

class Tx:
    def __init__(self):
        self.org,self.actor,self.unit,self.station=(uuid4() for _ in range(4))
        self.raw={"photo_id":uuid4(),"record_id":uuid4(),"current_assignment_id":uuid4(),
                  "capture_at":datetime(2026,10,1,tzinfo=UTC),"time_source":"DEVICE",
                  "latitude":0.0,"longitude":0.0,"coordinate_system":"WGS84","accuracy_m":0}
        self.current={**self.raw,"effective_capture_at":self.raw["capture_at"],"time_basis":"USER_REPORTED",
                      "location_override":{"latitude":10.0,"longitude":10.0,"coordinate_system":"WGS84","accuracy_m":0}}
        self.old={"assignment_id":self.raw["current_assignment_id"],"assignment_version":2,"method":"AUTO",
                  "state":"UNASSIGNED","cycle_id":None,"unit_id":None,"geometry_version_id":None}
        self.assignments=[]; self.geometry=None
    def admin(self,**_): pass
    def resource(self,*_): return {"unit_id":self.unit,"station_id":self.station}
    def command(self,_kind,_body,apply): return apply()
    def one(self,sql,params=()):
        if 'max(version)' in sql: return {"version":0}
        if 'photo_assignment_revisions' in sql: return self.old
        raise AssertionError(sql)
    def all(self,sql,params=()):
        if 'FROM farm.photo_records' in sql:
            return [dict(self.current if 'effective_capture_at' in sql else self.raw)]
        if 'unit_geometry_versions' in sql: return [self.geometry]
        if 'unit_cycles' in sql or 'photo_batch_contexts' in sql: return []
        raise AssertionError(sql)
    def execute(self,*_): pass
    def insert(self,table,body):
        if table=='unit_geometry_versions':
            self.geometry={**body,"shape":body['shape'].obj,"geometry_id":uuid4(),"station_id":self.station}
            return self.geometry
        if table=='photo_assignment_revisions':
            value={**body,"assignment_id":uuid4()};self.assignments.append(value);return value
        raise AssertionError(table)


@pytest.mark.parametrize("case", ["corrected_location", "original_location", "cleared_capture_time"])
def test_geometry_retries_current_photo_content_without_rearchiving_old_metadata(monkeypatch, case):
    tx = Tx()
    if case == "original_location":
        tx.current["location_override"] = None
    elif case == "cleared_capture_time":
        tx.current.update(effective_capture_at=None, time_basis="UNKNOWN", location_override=None)
    seen = []
    assign = media.assign
    def track(transaction, photo):
        seen.append(dict(photo))
        return assign(transaction, photo)
    monkeypatch.setattr(media, "assign", track)
    monkeypatch.setattr(media.photo_dates, "freeze", lambda *_: None)
    service = SimpleNamespace(context=lambda *_: {"user_id":tx.actor}, run=lambda _actor,_org,apply:apply(tx))
    app = install_farm_routes(FastAPI(), service=service)
    body = models.GeometryCreate(client_command_id=uuid4(), expected_version=1, coordinate_system="WGS84",
        polygon=[(-1,-1),(1,-1),(1,1),(-1,1),(-1,-1)], source="本地测试",
        valid_from=datetime(2026,1,1,tzinfo=UTC), accuracy_m="0")
    with TestClient(app) as client:
        response = client.post(f"/api/iot/farm/v1/organizations/{tx.org}/units/{tx.unit}/geometry", json=body.model_dump(mode="json"))
    assert response.status_code == 200
    assert len(seen) == 1
    if case == "original_location":
        assert tx.assignments[-1]["unit_id"] == tx.unit
        assert tx.assignments[-1]["state"] == "UNIT_ONLY"
    else:
        assert not any(row["unit_id"] == tx.unit for row in tx.assignments)
        if case == "corrected_location":
            assert seen[0]["latitude"] == 10.0 and seen[0]["longitude"] == 10.0
        else:
            assert seen[0]["capture_at"] is None and seen[0]["time_source"] == "UNKNOWN"
