"""正常IAM会话下的塘级查询与游标回归，不连接外部服务。"""

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_phase5_corrections import API_PREFIX, NOW, ORIGIN, _client, _repo

from huahai_iot_admin import AdminSettings, InMemoryAdminRepository, create_admin_app, pond_telemetry
from huahai_iot_farm.repository import FarmError


@pytest.fixture
def pond_http(monkeypatch):
    repo = _repo()

    def no_legacy_series(_self):
        # Match the actual PG-only repository, which has no legacy TD adapter.
        raise AttributeError("query_telemetry_series")

    monkeypatch.setattr(type(repo), "query_telemetry_series", property(no_legacy_series))
    original, _ = _client(repo, "maker")
    app = create_admin_app(
        repository=repo,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN})),
        now=lambda: NOW,
        farm_service=SimpleNamespace(repository=SimpleNamespace()),
    )
    client = TestClient(app, base_url=ORIGIN)
    client.cookies.update(original.cookies)
    return client


def test_latest_two_pages_do_not_lose_same_metric_sources(pond_http, monkeypatch):
    rows = [
        {
            "station_id": "station-a",
            "sensor_id": None,
            "metric_code": 41206,
            "telemetry_id": "channel-" + identifier,
            "observed_at": timestamp,
        }
        for identifier, timestamp in [("z", "2026-09-02T15:00:00+00:00"), ("a", "2026-09-02T15:01:00+00:00")]
    ]
    monkeypatch.setattr(pond_telemetry, "read", lambda *args, **kwargs: list(rows))
    params = {"station_id": "station-a", "unit_id": str(uuid4()), "limit": 1}
    first = pond_http.get(API_PREFIX + "/telemetry/latest", params=params)
    assert first.status_code == 200
    second = pond_http.get(
        API_PREFIX + "/telemetry/latest", params={**params, "cursor": first.headers["X-Next-Cursor"]}
    )
    assert second.status_code == 200
    ids = [row["telemetry_id"] for page in [first, second] for row in page.json()["data"]]
    assert ids == ["channel-a", "channel-z"]
    assert "X-Next-Cursor" not in second.headers


@pytest.mark.parametrize(
    "path,extra",
    [
        ("/telemetry/latest", {}),
        ("/telemetry/series", {"time_from": "2026-09-01T00:00:00Z", "time_to": "2026-09-02T00:00:00Z"}),
    ],
)
def test_missing_pond_cannot_fall_back_to_whole_base(pond_http, monkeypatch, path, extra):
    calls = []
    monkeypatch.setattr(pond_telemetry, "read", lambda *args, **kwargs: calls.append(args))
    response = pond_http.get(API_PREFIX + path, params={"station_id": "station-a", **extra})
    assert response.status_code == 422 and response.json()["error"]["reason_code"] == "POND_REQUIRED"
    assert not calls


def test_history_directory_is_available_without_a_published_screen(pond_http, monkeypatch):
    seen = []
    station_reads = []
    get_station = InMemoryAdminRepository.get_station

    def counted_station(repo, identifier):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        station_reads.append(identifier)
        return get_station(repo, identifier)

    def channels(*args, **kwargs):
        seen.append((args, kwargs))
        return [{"channel_id": "old-channel", "unit": "mg/L", "asset_id": "old-probe"}]

    monkeypatch.setattr(pond_telemetry, "channels", channels)
    monkeypatch.setattr(InMemoryAdminRepository, "get_station", counted_station)
    unit = str(uuid4())
    response = pond_http.get(
        API_PREFIX + "/telemetry/channels",
        params={
            "station_id": "station-a",
            "unit_id": unit,
            "time_from": "2026-09-01T00:00:00Z",
            "time_to": "2026-09-02T00:00:00Z",
        },
    )
    assert response.status_code == 200
    assert response.json()["data"]["complete"] is True
    assert seen[0][0][-1] == unit
    assert station_reads == ["station-a"]

def test_history_uses_scoped_pond_reader_without_legacy_td_adapter(pond_http, monkeypatch):
    unit, gateway, point, physical = [str(uuid4()) for _ in range(4)]
    original = {"value_text": "5.00", "source_type": "DEVICE"}
    fact = {
        "observation_event_id": "sample-1", "observed_at": "2026-09-01T10:00:00Z",
        "original": original, "point_name": None,
    }
    seen = []

    def series(*args, **kwargs):
        seen.append((args, kwargs))
        return [fact]

    monkeypatch.setattr(pond_telemetry, "read", series)
    response = pond_http.get(API_PREFIX + "/telemetry/series", params={
        "station_id": "station-a", "unit_id": unit,
        "time_from": "2026-09-01T00:00:00Z", "time_to": "2026-09-02T00:00:00Z",
        "gateway_id": gateway, "channel_id": "channel-1", "metric_code": 41206,
        "point_id": point, "physical_asset_id": physical, "asset_id": "probe-1", "output_unit": "mg/L",
    })
    assert response.status_code == 200 and response.json()["data"] == [fact]
    (args, kwargs), = seen
    assert args[-1] == unit and args[-2].station_id == "station-a"
    assert kwargs["after"] == "" and kwargs["limit"] == 50
    assert {key: kwargs[key] for key in ("latest", "metric", "gateway", "channel", "point",
                                        "physical", "asset", "output_unit")} == {
        "latest": False, "metric": 41206, "gateway": gateway, "channel": "channel-1",
        "point": point, "physical": physical, "asset": "probe-1", "output_unit": "mg/L",
    }


@pytest.mark.parametrize("state", ["READY", "BUILDING", "UNAVAILABLE"])
def test_admin_history_uses_index_and_keeps_pending_work(state, monkeypatch):
    source = {"channel_id": "device", "source_types": ["DEVICE"]}
    items = [source, {"channel_id": "test", "source_types": ["TEST_GENERATOR"]}]
    tx = SimpleNamespace()
    events = []

    def legacy(*args):
        events.append("legacy")
        return {"items": items}

    def run(service, user, station, unit, operation):
        result = operation(tx)
        events.append("completed")
        return result

    tx.one = legacy
    reason = "HISTORY_INDEX_NOT_INSTALLED" if state == "UNAVAILABLE" else None
    monkeypatch.setattr(pond_telemetry, "_run", run)
    monkeypatch.setattr(pond_telemetry.history_projection, "read_catalog", lambda *args: {
        "state": state, "items": items if state == "READY" else [], "reason_code": reason,
    })
    station = SimpleNamespace(data_truth="FIELD_UNVERIFIED", source_type="DEVICE")
    if state == "BUILDING":
        with pytest.raises(FarmError) as error:
            pond_telemetry.channels(None, None, station, "pond", since=NOW, until=NOW)
        assert error.value.code == "HISTORY_INDEX_UPDATING"
    else:
        assert pond_telemetry.channels(None, None, station, "pond", since=NOW, until=NOW) == [source]
    assert events == (["legacy", "completed"] if state == "UNAVAILABLE" else ["completed"])


def test_admin_series_keeps_exact_source_and_existing_sampling(monkeypatch):
    sample = {"original": {"source_type": "DEVICE", "value_text": "4.1900"}}
    calls = []

    def read_index(tx, unit, metric, start, end, **source):
        calls.append((unit, metric, end - start, source))
        return {"state": "READY", "items": [sample]}

    monkeypatch.setattr(pond_telemetry.history_projection, "read_series", read_index)
    monkeypatch.setattr(pond_telemetry, "_run", lambda service, user, station, unit, query: query(None))
    station = SimpleNamespace(data_truth="FIELD_UNVERIFIED", source_type="DEVICE")
    source = {"gateway": "box", "channel": "water", "point": "bottom", "physical": "probe",
              "asset": "asset", "output_unit": "mg/L", "unregistered_source": False}
    assert pond_telemetry.read(None, None, station, "pond", latest=False, metric=41206,
                               since=NOW, until=NOW + timedelta(days=7), **source) == [sample]
    assert calls == [("pond", 41206, 604800000, {**source, "buckets": 500})]
