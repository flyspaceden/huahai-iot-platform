"""天气绑定与批次的假事务测试；不发真实网络请求、不接旧库。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_farm import alert_weather as w
from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.repository import FarmError

ORG, STATION, ACTOR = uuid4(), uuid4(), uuid4()
NOW = datetime.now(UTC)
STATION_ROW = {
    "organization_id": ORG,
    "station_id": STATION,
    "latitude": 31,
    "longitude": 121,
    "version": 1,
    "name": "合成基地",
    "source_type": "MANUAL",
    "data_truth": "REAL",
}
PROOF = {**STATION_ROW, "coordinate_system": "WGS84"}


class Tx:
    org, actor = ORG, ACTOR

    def __init__(self):
        self.source = {
            "version": 1,
            "provider": "TENCENT_LOCATION",
            "station_snapshot": w._position(STATION_ROW),
            "location_proof": PROOF,
            "observed_point_ids": [],
        }
        self.request, self.batch, self.writes, self.receipts = None, None, [], {}
        self.codes = {"iot.weather.read", "iot.weather.configure"}
        self.whole_station = True

    def is_company_permission_owner(self):
        return False

    def permissions(self):
        return self.codes

    def require(self, code):
        if code not in self.codes:
            raise FarmError("SCOPE_FORBIDDEN", code, 403)

    def resource(self, kind, value):
        if kind == "station" and not self.whole_station:
            raise FarmError("RESOURCE_NOT_FOUND", "not found", 404)
        return STATION_ROW

    def one(self, sql, params=()):
        if "FROM farm.alert_weather_sources" in sql:
            return self.source
        if "FROM farm.alert_weather_refreshes" in sql:
            return self.request
        if "FROM farm.alert_weather_batches" in sql:
            return self.batch
        if "environment_source_point_options" in sql:
            return {"items": []}
        return None

    def execute(self, sql, params=()):
        self.writes.append((sql, params))
        if "SET status='FETCHING'" in sql:
            self.request["status"] = "FETCHING"

    def insert(self, table, values):
        row = {key: value.obj if hasattr(value, "obj") else value for key, value in values.items()}
        self.writes.append((table, row))
        if table == "alert_weather_refreshes":
            self.request = row
        if table == "alert_weather_batches":
            self.batch = row
        return row

    def command(self, route, body, fn):
        key = body.client_command_id
        if key not in self.receipts:
            self.receipts[key] = fn()
        return self.receipts[key]


@pytest.fixture
def tx(monkeypatch):
    monkeypatch.setattr(w.weather, "target", lambda *args: dict(STATION_ROW))
    return Tx()


def test_old_read_or_only_one_pond_scope_cannot_change_base_source(tx):
    body = w.SourceSave(
        client_command_id=uuid4(), expected_version=1, provider="TENCENT_LOCATION", reason="合成"
    )
    tx.codes.discard("iot.weather.configure")
    with pytest.raises(FarmError):
        w.save(tx, STATION, body, PROOF)
    tx.codes.add("iot.weather.configure")
    tx.whole_station = False
    with pytest.raises(FarmError):
        w.save(tx, STATION, body, PROOF)
    assert not tx.writes


def test_forecast_binding_requires_matching_real_location_proof(tx):
    body = w.SourceSave(
        client_command_id=uuid4(), expected_version=1, provider="TENCENT_LOCATION", reason="合成"
    )
    with pytest.raises(FarmError) as error:
        w.save(tx, STATION, body, {**PROOF, "latitude": 0})
    assert error.value.code == "DEPENDENCY_NOT_READY" and not tx.writes


def test_unlisted_environment_point_cannot_be_saved_or_audited(tx):
    body = w.SourceSave(
        client_command_id=uuid4(),
        expected_version=1,
        observed_point_ids=[uuid4()],
        reason="仅本地验证拒绝范围",
    )
    with pytest.raises(FarmError, match="本基地已接通的环境测点") as error:
        w.save(tx, STATION, body, None)
    assert error.value.status == 422 and not tx.writes


def test_saved_regional_reference_is_not_stripped_from_version_or_forecast(tx, monkeypatch):
    from huahai_iot_farm import alert_rule_center

    monkeypatch.setattr(alert_rule_center, "_audit", lambda *args: (
        uuid4(), {"revision_id": uuid4()}, {"record_id": uuid4()},
    ))
    original = tx.one

    def one(sql, params=()):
        if "INSERT INTO farm.alert_weather_sources" in sql:
            return {"organization_id": params[0], "station_id": params[1], "version": params[2],
                    "provider": params[3], "location_proof": params[4].obj,
                    "station_snapshot": params[5].obj, "record_id": params[6],
                    "updated_by": params[7], "observed_point_ids": params[8]}
        return original(sql, params)

    tx.one = one
    proof = {**PROOF, "basis": "REGIONAL_REFERENCE", "source": "平冈区域参考", "accuracy_m": 1000,
             "private_key": "must-not-enter-version"}
    row = w.save(tx, STATION, w.SourceSave(client_command_id=uuid4(), expected_version=1,
                 provider="TENCENT_LOCATION", reason="启用区域天气"), proof)
    assert row["location_proof"]["basis"] == "REGIONAL_REFERENCE"
    assert row["location_proof"]["source"] == "平冈区域参考" and row["location_proof"]["accuracy_m"] == 1000
    assert row["location_proof"]["not_field_location_proof"] is True
    assert "private_key" not in row["location_proof"]
    tx.source = row
    assert w.sources(tx, STATION)["forecast"]["location_basis"] == "REGIONAL_REFERENCE"
    tx.batch = {"batch_id": uuid4(), "valid_until": NOW + timedelta(hours=2),
                "payload": {"state": "PARTIAL", "items": []}}
    assert w.forecast(tx, STATION)["location_source"] == "平冈区域参考"


def test_refresh_claim_prevents_concurrent_or_unknown_result_duplicate_external_call(tx):
    body = w.Refresh(client_command_id=uuid4(), expected_version=1, reason="合成读取")
    first = w.prepare_refresh(tx, STATION, body)
    request_id = first["request"]["request_id"]
    assert w.claim_refresh(tx, request_id)["claimed"] is True
    replay = w.prepare_refresh(tx, STATION, body)
    assert replay["request"]["request_id"] == request_id
    assert w.claim_refresh(tx, request_id)["claimed"] is False
    assert sum(table == "alert_weather_refreshes" for table, _ in tx.writes) == 1


def test_source_changed_while_transport_was_running_rejects_batch(tx):
    body = w.Refresh(client_command_id=uuid4(), expected_version=1, reason="合成读取")
    request_id = w.prepare_refresh(tx, STATION, body)["request"]["request_id"]
    w.claim_refresh(tx, request_id)
    tx.source = {**tx.source, "version": 2}
    value = {"state": "AVAILABLE", "items": [{"temperature_c": "1"}]}
    result = w.finish_refresh(tx, request_id, value)
    assert result["status"] == "STALE" and tx.batch is None


def test_forecast_rows_keep_future_valid_time_and_publication_time_separate(tx, monkeypatch):
    valid = NOW + timedelta(hours=1)
    batch_id = uuid4()
    monkeypatch.setattr(
        w,
        "forecast",
        lambda *args: {
            "state": "PARTIAL",
            "source_version": 3,
            "batch_id": batch_id,
            "valid_until": (NOW + timedelta(hours=24)).isoformat(),
            "items": [{"valid_at": valid.isoformat(), "temperature_c": "1", "issued_at": NOW.isoformat()}],
        },
    )
    rows = w.inputs(tx, STATION, uuid4(), NOW)
    assert rows[0]["source_type"] == "WEATHER_FORECAST"
    assert rows[0]["calibration_state"] == "NOT_APPLICABLE"
    assert rows[0]["issued_at"] == NOW.isoformat() and rows[0]["valid_at"] == valid.isoformat()
    assert rows[0]["metric_code"] == 41101 and rows[0]["source_version"] == 3


def test_refresh_api_calls_transport_outside_transactions_and_reauthenticates(monkeypatch):
    from huahai_iot_farm import weather_forecast

    state = {"in_tx": False, "auth": 0, "transport": 0}
    request_id = uuid4()

    def context(*args):
        state["auth"] += 1
        return {"user_id": ACTOR}

    def run(actor, org, fn):
        assert not state["in_tx"]
        state["in_tx"] = True
        try:
            return fn(None)
        finally:
            state["in_tx"] = False

    def fake_forecast(*args, **kwargs):
        assert not state["in_tx"]
        state["transport"] += 1
        return {"state": "PARTIAL", "items": []}

    monkeypatch.setattr(
        w,
        "prepare_refresh",
        lambda *args: {"request": {"request_id": request_id}, "station": STATION_ROW, "proof": PROOF},
    )
    monkeypatch.setattr(w, "claim_refresh", lambda *args: {"claimed": True})
    monkeypatch.setattr(
        w,
        "finish_refresh",
        lambda *args: {"request_id": request_id, "status": "FAILED", "forecast": args[-1]},
    )
    monkeypatch.setattr(weather_forecast, "for_station", fake_forecast)
    service = SimpleNamespace(context=context, run=run, weather_provider=object())
    app = install_farm_routes(FastAPI(), service=service)
    with TestClient(app) as client:
        response = client.post(
            f"/api/iot/farm/v1/organizations/{ORG}/stations/{STATION}/weather-forecast/refresh",
            json={"client_command_id": str(uuid4()), "expected_version": 1, "reason": "合成读取"},
        )
    assert response.status_code == 200
    assert state["transport"] == 1 and state["auth"] == 2
