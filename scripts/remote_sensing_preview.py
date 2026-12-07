"""仅回环本地预览：账户和地图点位为夹具，遥感来自真实数据文件。"""

from types import SimpleNamespace
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from huahai_iot_admin.models import AdminUser, DataTruth, OrganizationRecord, StationRecord, SystemRole
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.screens import install_screen_routes

YONGXING = "8a8f96a4-ca51-409a-8ac2-418db39b3785"
MAOMING = "00000000-0000-0000-0000-000000000016"
PREFIX = "/api/iot/admin/v1"
COOKIE = "huahai_rs_local_preview"


class PreviewSession(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["platform", "company-a", "company-b"]


def create_preview_app():
    orgs = [
        OrganizationRecord(o, name, "ACTIVE", DataTruth.TEST_ONLY, "TEST_GENERATOR", "本地权限夹具", False)
        for o, name in [("preview-a", "示例养殖合作社（本地权限夹具）"), ("preview-b", "茂名公司（本地权限夹具）")]
    ]
    points = [
        (YONGXING, "preview-a", "示例基地", "阳江市", 21.73, 111.9, "AQUACULTURE"),
        ("local-overlap-a", "preview-a", "阳江同城基地甲（交互夹具）", "阳江市", 21.73, 111.9, "AQUACULTURE"),
        ("local-overlap-b", "preview-b", "阳江同城基地乙（交互夹具）", "阳江市", 21.73, 111.9, "AQUACULTURE"),
        (MAOMING, "preview-b", "茂名特色种植基地", "茂名市", 21.6627, 110.9255, "CROP"),
    ]
    stations = [
        StationRecord(
            s,
            o,
            s,
            name,
            "ACTIVE",
            "TEST_GENERATOR",
            DataTruth.TEST_ONLY,
            "本地点位夹具，非实测位置",
            False,
            station_type=kind,
            province="广东省",
            city=city,
            latitude=lat,
            longitude=lon,
        )
        for s, o, name, city, lat, lon, kind in points
    ]
    repo = InMemoryAdminRepository(organizations=orgs, stations=stations)
    users = {
        "platform": AdminUser(
            "local-platform",
            "platform",
            "平台管理员（本地模拟）",
            "not-a-password",
            frozenset({SystemRole.PLATFORM_SUPER_ADMIN}),
        ),
        "company-a": AdminUser(
            "local-a",
            "a",
            "示例养殖合作社（本地模拟）",
            "not-a-password",
            frozenset({SystemRole.ORG_ADMIN}),
            frozenset({"preview-a"}),
        ),
        "company-b": AdminUser(
            "local-b",
            "b",
            "茂名公司（本地模拟）",
            "not-a-password",
            frozenset({SystemRole.ORG_ADMIN}),
            frozenset({"preview-b"}),
        ),
    }
    sessions = {str(uuid4()): user for user in users.values()}
    app = FastAPI()

    @app.post(PREFIX + "/local-preview/session")
    async def local_session(request: Request, value: PreviewSession):
        if request.headers.get("origin") not in {"http://127.0.0.1:4174", "http://localhost:4174"}:
            raise HTTPException(403)
        role = value.role
        token = next(key for key, user in sessions.items() if user is users[role])
        response = JSONResponse({"role": role})
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=3600)
        return response

    def require(request, csrf=False):
        user = sessions.get(request.cookies.get(COOKIE))
        if user is None:
            raise HTTPException(401)
        # 此预览只读，不提供大屏配置/发布等写入的授权。
        if csrf:
            raise HTTPException(403)
        return SimpleNamespace(user=user)

    install_screen_routes(
        app,
        repository=repo,
        require_session=require,
        success=lambda request, value: JSONResponse({"data": value}),
        api_error=lambda status, reason, message: HTTPException(status, reason),
    )
    return app


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(create_preview_app(), host="127.0.0.1", port=8081)
