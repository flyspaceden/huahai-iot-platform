from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from huahai_iot.api import create_app
from huahai_iot.config import Settings


def test_disabled_legacy_dashboard_closes_rest_and_stream_but_keeps_health():
    settings = replace(Settings.from_env(), public_dashboard_enabled=False)
    with TestClient(create_app(settings=settings)) as client:
        for path in ["stations", "stations/known/latest", "dashboard/overview", "stations/known/channels"]:
            response = client.get("/api/iot/v1/" + path)
            assert response.status_code == 404
            assert response.headers["cache-control"] == "no-store"
        with pytest.raises(WebSocketDisconnect), client.websocket_connect("/api/iot/v1/dashboard/stream"):
            pass
        assert client.get("/healthz").status_code == 200
        # 原管理操作仍走其原有鉴权，不被只读大屏开关无差别关闭。
        response = client.post("/api/iot/v1/stations/known/decision-advice/water-quality", json={})
        assert response.status_code != 404
