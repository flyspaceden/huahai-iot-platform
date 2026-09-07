from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT = (ROOT / "dashboard" / "huahai-dashboard-client.js").read_text(
    encoding="utf-8"
)


def test_dashboard_adapter_uses_registry_rest_and_websocket_without_random_data() -> None:
    assert "/api/iot/v1/metrics" in CLIENT
    assert "/api/iot/v1/stations" in CLIENT
    assert "/api/iot/v1/dashboard/stream" in CLIENT
    assert "max_points_per_code" in CLIENT
    assert "start_at" in CLIENT
    assert "display_interval_seconds" in CLIENT
    assert "recommended_interval_seconds" not in CLIENT
    assert 'event.event === "stream.gap"' in CLIENT
    assert 'event.event !== "telemetry.enqueued"' in CLIENT
    assert 'event.event === "telemetry.persisted"' in CLIENT
    assert 'event.event === "observation.persisted"' in CLIENT
    assert 'event: "stations.snapshot"' in CLIENT
    assert 'metric.storage?.includes("tdengine")' in CLIENT
    assert 'event.event === "advice.approved"' in CLIENT
    assert 'event: "advice.snapshot"' in CLIENT
    assert "this.runId = 0" in CLIENT
    assert "runId !== this.runId" in CLIENT
    assert "runId === this.runId" in CLIENT
    assert "this.socket.onopen" in CLIENT
    assert "this.onConnection({ state: \"open\" })" in CLIENT
    assert "this.onConnection({ state: \"reconnecting\" })" in CLIENT
    assert 'channel: "websocket"' in CLIENT
    assert "Math.random" not in CLIENT
    assert "localStorage" not in CLIENT
