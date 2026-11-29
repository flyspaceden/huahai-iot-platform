from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot_admin.aeration_advice import DO_POINT, YONGXING_STATION
from huahai_iot_admin.water_monitor import MonitorRule, install_water_monitor_routes

# 11-21 现场换网关后的当前绑定（网关/通道/资产不再写死在生产代码里）。
DO_CHANNEL = "3466fb04-0000-4000-8000-000000000001"
DO_GATEWAY = "07ffd967-0000-4000-8000-000000000001"
DO_ASSET = "32ebaaf0-0000-4000-8000-000000000001"


@pytest.mark.parametrize("path", [
    "/api/iot/admin/v1/water-monitor",
    "/api/iot/admin/v1/screen-overview/water-monitor",
])
def test_authorized_screen_refresh_exposes_same_station_prediction_only(path):
    now = datetime(2026, 10, 23, 11, tzinfo=UTC)
    other, organization = str(uuid4()), str(uuid4())
    channels = [
        {"gateway_id": DO_GATEWAY, "channel_id": channel, "asset_id": asset, "point_id": DO_POINT,
         "metric_code": code, "unit": unit, "config_revision": 11, "binding_revision": 1}
        for channel, asset, code, unit in [(DO_CHANNEL, DO_ASSET, 41206, "mg/L"),
                                         (str(uuid4()), str(uuid4()), 41201, "℃")]
    ]

    class Repo:
        def get_station(self, key):
            return SimpleNamespace(station_id=key, organization_id=organization, status="ACTIVE",
                                   source_type="DEVICE") if key in (YONGXING_STATION, other) else None

        def get_organization(self, key):
            return SimpleNamespace(status="ACTIVE") if key == organization else None

    class Store:
        def __init__(self):
            rules = []
            for channel in channels:
                rule = MonitorRule(
                    metric_code=channel["metric_code"], channel_id=channel["channel_id"]
                ).model_dump()
                rule["binding"] = {**channel, "config_revision": 13}
                rules.append(rule)
            self.current = {"version": 1, "state_version": 0,
                            "config": {"enabled": True, "rules": rules},
                            "state": {"channels": {}, "events": []}}
            self.current["state"]["channels"][f"{DO_GATEWAY}:{DO_CHANNEL}"] = {
                "history": [{"at": (now - timedelta(seconds=s)).isoformat(), "value": 8,
                             "quality": "SUSPECT", "gap_before": False} for s in (180, 120, 60)],
                "last_at": (now - timedelta(seconds=60)).isoformat(),
            }

        def read(self, station):
            return deepcopy(self.current)

        def history(self, station):
            return {"items": [{"id": "saved", "status": "OPEN"}], "has_more": False}

        def write_forbidden(self, *args, **kwargs):
            pytest.fail("旧联调阈值、状态不得由大屏读请求写入")

        initialize = save = state = write_forbidden

    class Reader:
        def catalog(self, station):
            return channels

        def observations(self, gateway, channel_id, **kwargs):
            channel = next(c for c in channels if c["channel_id"] == channel_id)
            seconds = (0, 60, 120, 180) if "since_ms" in kwargs else (0,)
            return [{**channel, "config_epoch": 1,
                     "observed_at_ms": int((now - timedelta(seconds=s)).timestamp() * 1000),
                     "value": 8 if channel_id == DO_CHANNEL else 29, "source_type": "DEVICE",
                     "quality": "SUSPECT", "calibration_state": "UNVERIFIED"} for s in seconds]

    def authenticated(request: Request):
        if request.headers.get("Authorization") != "test":
            raise HTTPException(401)
        return SimpleNamespace(user=SimpleNamespace(user_id=str(uuid4())))

    app = FastAPI()
    install_water_monitor_routes(
        app, repo=Repo(), store=Store(), reader=Reader(), clock=lambda: now,
        authenticated_dependency=Depends(authenticated), write_dependency=Depends(authenticated),
        success=lambda request, value, status_code: JSONResponse(value, status_code=status_code),
        api_error=lambda code, reason, message: HTTPException(code, detail=reason),
        can_access_station=lambda user, station: station.station_id == YONGXING_STATION,
    )
    with TestClient(app) as client:
        assert client.get(path, params={"station_id": YONGXING_STATION}).status_code == 401
        denied = client.get(path, params={"station_id": other}, headers={"Authorization": "test"})
        assert denied.status_code == 404 and "aeration_advice" not in denied.text
        result = client.get(path, params={"station_id": YONGXING_STATION}, headers={"Authorization": "test"})
        assert result.status_code == 200
        value = result.json()
        advice = value["aeration_advice"]
        assert advice["station_id"] == YONGXING_STATION
        assert advice["recommended_count"] == 5 and advice["saved_kwh"] == 9
        assert advice["control_enabled"] is False
        assert value["metrics"] == value["readings"] == []
        assert value["evaluation_mode"] == "HISTORICAL_ONLY" and value["current_evaluation_enabled"] is False
        assert value["events"] == [{"id": "saved", "status": "OPEN"}] and "state" not in value
        assert all(r["binding"]["config_revision"] == 13 for r in value["config"]["rules"])
        assert result.headers["Cache-Control"] == "private, no-store"
