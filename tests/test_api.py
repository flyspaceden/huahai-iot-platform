from __future__ import annotations

import asyncio
import atexit
import json
import os
import tempfile
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from huahai_iot.api import create_app
from huahai_iot.config import Settings
from huahai_iot.protocol import SourceType
from huahai_iot.repository import InMemoryPlatformRepository
from huahai_iot.service import PlatformService
from huahai_iot.simulator import demo_payloads

ADMIN_TOKEN = "huahai-demo-admin-token-32-characters-minimum"
ADMIN_HEADERS = {"X-Huai-Admin-Token": ADMIN_TOKEN}
TEST_TOKEN = "huahai-test-ingest-token-32-characters-minimum"
_test_token_fd, _test_token_name = tempfile.mkstemp(prefix="huahai-test-token-")
os.close(_test_token_fd)
TEST_TOKEN_PATH = Path(_test_token_name)
TEST_TOKEN_PATH.write_text(TEST_TOKEN, encoding="utf-8")
TEST_TOKEN_PATH.chmod(0o600)
atexit.register(TEST_TOKEN_PATH.unlink, missing_ok=True)


def _settings(token_file: Path | None = None) -> Settings:
    return Settings(
        environment="demo",
        api_host="127.0.0.1",
        api_port=8080,
        tcp_host="127.0.0.1",
        tcp_port=10010,
        max_jsonl_bytes=16_384,
        storage_backend="memory",
        postgres_dsn=None,
        tdengine_url=None,
        tdengine_database="huahai_telemetry",
        allow_test_source=True,
        test_ingest_token_file=str(TEST_TOKEN_PATH),
        enable_control_api=token_file is not None,
        admin_token_file=None if token_file is None else str(token_file),
    )


def _token_file(tmp_path: Path) -> Path:
    token_file = tmp_path / "admin.token"
    token_file.write_text(ADMIN_TOKEN, encoding="utf-8")
    token_file.chmod(0o600)
    return token_file


def _client(
    *, token_file: Path | None = None, repository: InMemoryPlatformRepository | None = None
) -> TestClient:
    return TestClient(
        create_app(
            settings=_settings(token_file),
            repository=repository or InMemoryPlatformRepository(),
        ),
        headers={"X-Huai-Test-Token": TEST_TOKEN},
    )


def _seed_trusted_device(repository: InMemoryPlatformRepository, timestamp: int) -> None:
    service = PlatformService(_settings(), repository)

    async def seed() -> None:
        for payload in demo_payloads(timestamp=timestamp):
            line = json.dumps(payload, ensure_ascii=False) + "\n"
            await service.ingest_line(line, source_type=SourceType.DEVICE)

    asyncio.run(seed())


def test_health_test_ingest_overview_and_raw_query() -> None:
    now = int(time.time())
    with _client() as client:
        assert client.get("/healthz").json()["status"] == "ok"
        assert client.get("/readyz").json()["storage_backend"] == "memory"
        assert client.get("/readyz").json()["test_generator"]["enabled"] is False
        metrics = client.get("/api/iot/v1/metrics").json()
        dissolved_oxygen = next(item for item in metrics if item["code"] == 41206)
        assert dissolved_oxygen["valid_min"] == 0.0
        assert dissolved_oxygen["valid_max"] == 1000.0
        payload = demo_payloads(timestamp=now)[2]
        response = client.post("/api/iot/v1/ingest/test", json=payload)
        assert response.status_code == 200
        assert response.json()["duplicate"] is False

        duplicate = client.post("/api/iot/v1/ingest/test", json=payload)
        assert duplicate.json()["duplicate"] is True
        overview = client.get("/api/iot/v1/dashboard/overview").json()
        assert overview["telemetry_count"] == 1
        assert overview["storage_backend"] == "memory"
        latest = client.get(
            "/api/iot/v1/stations/aquaculture_station_01/latest?codes=41206"
        ).json()
        assert latest[0]["value"] == 6.8
        assert latest[0]["source_type"] == "TEST_GENERATOR"
        assert latest[0]["freshness"] == "FRESH"
        assert latest[0]["expected_interval_seconds"] == 300
        start_at = datetime.fromtimestamp(now - 1, tz=UTC).isoformat()
        end_at = datetime.fromtimestamp(now + 1, tz=UTC).isoformat()
        series = client.get(
            "/api/iot/v1/stations/aquaculture_station_01/series",
            params={
                "codes": "41206",
                "start_at": start_at,
                "end_at": end_at,
                "max_points_per_code": 1,
            },
        )
        assert series.status_code == 200
        assert len(series.json()) == 1

        unknown_query_code = client.get(
            "/api/iot/v1/stations/aquaculture_station_01/latest?codes=49999"
        )
        assert unknown_query_code.status_code == 422


def test_enabled_protocol_cadence_generator_is_visible_and_labelled() -> None:
    settings = replace(_settings(), demo_generator_enabled=True)
    repository = InMemoryPlatformRepository()
    with TestClient(create_app(settings=settings, repository=repository)) as client:
        ready = client.get("/readyz")
        latest = client.get(
            "/api/iot/v1/stations/aquaculture_station_01/latest?codes=41206"
        )
    assert ready.status_code == 200
    generator = ready.json()["test_generator"]
    assert generator["enabled"] is True
    assert generator["profile"] == "aquaculture"
    assert generator["running"] is True
    assert generator["last_error_type"] is None
    from huahai_iot.demo_generator import AQUACULTURE_CODES

    assert generator["accepted_total"] == len(AQUACULTURE_CODES)
    assert latest.json()[0]["source_type"] == "TEST_GENERATOR"
    assert latest.json()[0]["time_source"] == "SERVER_RECEIVE"


def test_http_test_ingest_requires_separate_file_token() -> None:
    payload = demo_payloads(timestamp=int(time.time()))[2]
    app = create_app(
        settings=_settings(), repository=InMemoryPlatformRepository()
    )
    with TestClient(app) as client:
        missing = client.post("/api/iot/v1/ingest/test", json=payload)
        wrong = client.post(
            "/api/iot/v1/ingest/test",
            json=payload,
            headers={"X-Huai-Test-Token": "wrong"},
        )
    assert missing.status_code == 401
    assert wrong.status_code == 401


def test_dashboard_stream_rejects_cross_origin_and_emits_same_origin_delta() -> None:
    payload = demo_payloads(timestamp=int(time.time()))[2]
    with _client() as client:
        with pytest.raises(WebSocketDisconnect) as rejected, client.websocket_connect(
            "/api/iot/v1/dashboard/stream",
            headers={"Origin": "https://evil.example"},
        ):
            pass
        assert rejected.value.code == 1008

        with client.websocket_connect(
            "/api/iot/v1/dashboard/stream",
            headers={"Origin": "http://testserver"},
        ) as websocket:
            response = client.post("/api/iot/v1/ingest/test", json=payload)
            event = websocket.receive_json()
        assert response.status_code == 200
        assert event["event"] == "telemetry.accepted"


def test_http_caller_cannot_claim_device_source() -> None:
    now = int(time.time())
    payload = demo_payloads(timestamp=now)[2]
    with _client() as client:
        assert client.post("/api/iot/v1/ingest", json=payload).status_code == 404
        accepted = client.post(
            "/api/iot/v1/ingest/test?source_type=DEVICE", json=payload
        )
        assert accepted.status_code == 200
        latest = client.get(
            "/api/iot/v1/stations/aquaculture_station_01/latest?codes=41206"
        ).json()
    assert latest[0]["source_type"] == "TEST_GENERATOR"


def test_same_second_different_value_returns_conflict_instead_of_overwrite() -> None:
    now = int(time.time())
    first = demo_payloads(timestamp=now)[2]
    conflicting = json.loads(json.dumps(first))
    conflicting["data"]["value"] = 8.9
    with _client() as client:
        assert client.post("/api/iot/v1/ingest/test", json=first).status_code == 200
        response = client.post("/api/iot/v1/ingest/test", json=conflicting)
        latest = client.get(
            "/api/iot/v1/stations/aquaculture_station_01/latest?codes=41206"
        ).json()
    assert response.status_code == 409
    assert latest[0]["value"] == first["data"]["value"]


def test_unknown_code_is_rejected_with_reason() -> None:
    payload = {
        "code": 41999,
        "data": {
            "node_id": "aquaculture_station_01",
            "timestamp": int(time.time()),
            "value": 1,
        },
    }
    with _client() as client:
        response = client.post("/api/iot/v1/ingest/test", json=payload)
    assert response.status_code == 422
    assert response.json()["reason_code"] == "unknown_production_code"


def test_control_routes_fail_closed_without_explicit_token() -> None:
    with _client() as client:
        response = client.post(
            "/api/iot/v1/stations/pond-01/decision-advice/water-quality",
            json={},
        )
    assert response.status_code == 403


def test_reviewed_advice_and_single_controlled_feeding_command(tmp_path: Path) -> None:
    now = int(time.time())
    repository = InMemoryPlatformRepository()
    _seed_trusted_device(repository, now)
    token_file = _token_file(tmp_path)

    with _client(token_file=token_file, repository=repository) as client:
        advice = client.post(
            "/api/iot/v1/stations/aquaculture_station_01/decision-advice/water-quality",
            json={"validity_minutes": 15},
            headers=ADMIN_HEADERS,
        )
        assert advice.status_code == 200, advice.text
        assert advice.json()["review_status"] == "PENDING_REVIEW"
        advice_id = advice.json()["advice_id"]

        public_pending = client.get(
            "/api/iot/v1/stations/aquaculture_station_01/decision-advice"
        )
        assert public_pending.json() == []
        review_queue = client.get(
            "/api/iot/v1/admin/stations/aquaculture_station_01/decision-advice",
            headers=ADMIN_HEADERS,
        )
        assert len(review_queue.json()) == 1

        reviewed = client.post(
            f"/api/iot/v1/decision-advice/{advice_id}/review",
            json={"decision": "APPROVED"},
            headers=ADMIN_HEADERS,
        )
        assert reviewed.status_code == 200, reviewed.text
        assert reviewed.json()["review_status"] == "APPROVED"
        assert reviewed.json()["reviewer"] == "demo-admin"
        assert len(
            client.get(
                "/api/iot/v1/stations/aquaculture_station_01/decision-advice"
            ).json()
        ) == 1

        plan_response = client.post(
            "/api/iot/v1/stations/aquaculture_station_01/feeding-plans",
            json={
                "batch_id": "batch-demo-01",
                "species": "grass-carp",
                "growth_stage": "adult",
                "policy_version": "demo-policy-v1",
                "base_feed_rate": 0.03,
                "already_fed_today_kg": 0,
                "remaining_windows": 3,
                "machine_and_batch_limit_kg": 20,
                "valid_minutes": 15,
            },
            headers=ADMIN_HEADERS,
        )
        assert plan_response.status_code == 200, plan_response.text
        assert plan_response.json()["node_id"] == "aquaculture_station_01"
        assert plan_response.json()["status"] == "PENDING_REVIEW"
        assert plan_response.json()["status_actor"] == "rule-engine"
        plan_id = plan_response.json()["plan_id"]

        changed = client.post(
            f"/api/iot/v1/feeding-plans/{plan_id}/transition",
            json={"target": "APPROVED"},
            headers=ADMIN_HEADERS,
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["status_actor"] == "demo-admin"

        command_payload = {
            "machine_id": "feeder-demo-01",
            "calibration_version": "cal-demo-v1",
            "rate_kg_per_sec": 0.1,
            "calibrated_at": datetime.now(UTC).isoformat(),
            "fed_or_reserved_today_kg": 0,
        }
        command = client.post(
            f"/api/iot/v1/feeding-plans/{plan_id}/command",
            json=command_payload,
            headers=ADMIN_HEADERS,
        )
        assert command.status_code == 200, command.text
        assert command.json()["command_status"] == "PENDING_NOT_DISPATCHED"
        wire = command.json()["wire_message"]
        assert wire["code"] == 30212
        assert set(wire["data"]) == {"node_id", "duration_sec"}
        assert repository.get_feeding_plan(plan_id).status.value == "APPROVED"

        duplicate = client.post(
            f"/api/iot/v1/feeding-plans/{plan_id}/command",
            json=command_payload,
            headers=ADMIN_HEADERS,
        )
        assert duplicate.status_code == 409

        forbidden_execution_state = client.post(
            f"/api/iot/v1/feeding-plans/{plan_id}/transition",
            json={"target": "DISPATCHED"},
            headers=ADMIN_HEADERS,
        )
        assert forbidden_execution_state.status_code == 400
        assert "dedicated sender" in forbidden_execution_state.json()["detail"]


def test_identity_fields_are_not_accepted_from_request(tmp_path: Path) -> None:
    token_file = _token_file(tmp_path)
    with _client(token_file=token_file) as client:
        response = client.post(
            "/api/iot/v1/decision-advice/not-found/review",
            json={"decision": "APPROVED", "reviewer": "forged-user"},
            headers=ADMIN_HEADERS,
        )
    assert response.status_code == 422


def test_test_generator_data_cannot_authorize_feeding(tmp_path: Path) -> None:
    now = int(time.time())
    token_file = _token_file(tmp_path)
    with _client(token_file=token_file) as client:
        for payload in demo_payloads(timestamp=now):
            assert (
                client.post("/api/iot/v1/ingest/test", json=payload).status_code
                == 200
            )
        response = client.post(
            "/api/iot/v1/stations/aquaculture_station_01/feeding-plans",
            json={
                "batch_id": "batch-demo-01",
                "species": "grass-carp",
                "growth_stage": "adult",
                "policy_version": "demo-policy-v1",
                "base_feed_rate": 0.03,
                "remaining_windows": 3,
                "machine_and_batch_limit_kg": 20,
            },
            headers=ADMIN_HEADERS,
        )
    assert response.status_code == 400
    assert "non-device source" in response.json()["detail"]
