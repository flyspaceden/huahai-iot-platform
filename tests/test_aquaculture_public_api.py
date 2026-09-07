from fastapi.testclient import TestClient

from huahai_iot.api import create_app
from huahai_iot.config import Settings
from huahai_iot.repository import InMemoryPlatformRepository


def settings():
    return Settings(
        environment="demo",
        api_host="127.0.0.1",
        api_port=8080,
        tcp_host="127.0.0.1",
        tcp_port=10010,
        max_jsonl_bytes=16384,
        storage_backend="memory",
        postgres_dsn=None,
        tdengine_url=None,
        tdengine_database="huahai_telemetry",
        allow_test_source=False,
    )


class ProjectionRepository(InMemoryPlatformRepository):
    def aquaculture_snapshot(self, station_id):
        assert station_id == "aquaculture_station_01"
        return {
            "station_id": "demo-station",
            "source_type": "TEST_GENERATOR",
            "data_truth": "TEST_ONLY",
            "units": [],
            "updated_at": None,
        }


def test_shared_projection_is_readonly_and_uncached():
    with TestClient(create_app(settings=settings(), repository=ProjectionRepository())) as client:
        path = "/api/iot/v1/stations/aquaculture_station_01/aquaculture"
        response = client.get(path)
        assert response.status_code == 200
        assert response.json()["data_truth"] == "TEST_ONLY"
        assert response.headers["cache-control"] == "no-store"
        assert client.post(path, json={"scenario_id": "critical"}).status_code == 405


def test_missing_adapter_never_falls_back_to_memory_data():
    with TestClient(create_app(settings=settings(), repository=InMemoryPlatformRepository())) as client:
        response = client.get("/api/iot/v1/stations/aquaculture_station_01/aquaculture")
        assert response.status_code == 503
        assert response.json()["detail"] == "AQUACULTURE_UNAVAILABLE"


def test_failed_database_has_sanitized_error():
    class BrokenRepository(ProjectionRepository):
        def aquaculture_snapshot(self, station_id):
            raise RuntimeError("private internal failure must not be returned")

    with TestClient(create_app(settings=settings(), repository=BrokenRepository())) as client:
        response = client.get("/api/iot/v1/stations/aquaculture_station_01/aquaculture")
        assert response.status_code == 503
        assert "private internal" not in response.text
