"""正常IAM会话下的塘级查询与游标回归，不连接外部服务。"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_phase5_corrections import API_PREFIX, NOW, ORIGIN, _client, _repo

from huahai_iot_admin import AdminSettings, create_admin_app, pond_telemetry


@pytest.fixture
def pond_http():
    repo = _repo()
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

    def channels(*args, **kwargs):
        seen.append((args, kwargs))
        return [{"channel_id": "old-channel", "unit": "mg/L", "asset_id": "old-probe"}]

    monkeypatch.setattr(pond_telemetry, "channels", channels)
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
