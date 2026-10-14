"""只读遥感结果；影像、摘要和轮廓共用实时公司/基地权限。"""

import json
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from fastapi import Request
from fastapi.responses import FileResponse

from .models import SystemRole

DATA_ROOT = Path(__file__).with_name("data") / "remote_sensing"
SUMMARY_KEYS = (
    "dataset_id",
    "version",
    "name",
    "station_id",
    "association",
    "ownership_status",
    "observed_at",
    "source",
    "analysis_pixel_m",
    "valid_area_pct",
    "candidate_count",
    "water_area_m2",
    "water_area_mu",
    "bbox_wgs84",
    "image_size",
    "conclusions",
    "credit",
)


@lru_cache(maxsize=1)
def datasets():
    # 固定版本数据可缓存；账号、角色和基地授权每次请求重新核验。
    result = []
    for path in sorted(DATA_ROOT.glob("*.json")):
        value = json.loads(path.read_text(encoding="utf-8"))
        if value["visibility"] not in {"PLATFORM_ONLY", "BASE"}:
            raise ValueError("Invalid remote visibility")
        if value["candidate_count"] != len(value["features"]):
            raise ValueError("Remote feature count differs")
        if Path(value["image_file"]).name != value["image_file"]:
            raise ValueError("Remote image must stay inside its data directory")
        result.append(value)
    return tuple(result)


def install_remote_sensing_routes(app, *, actor, station_for_dataset, reply, fail):
    prefix = "/api/iot/admin/v1/remote-sensing"

    def catalog():
        try:
            return datasets()
        except (OSError, ValueError, KeyError, TypeError):
            fail(503, "REMOTE_DATA_UNAVAILABLE")

    def allowed(principal, roles, value):
        if value["station_id"]:
            if not station_for_dataset(principal.user, roles, value["station_id"]):
                return False
        elif SystemRole.PLATFORM_SUPER_ADMIN not in roles or principal.user.has_station_scope_limit:
            return False
        if value["visibility"] == "PLATFORM_ONLY":
            return SystemRole.PLATFORM_SUPER_ADMIN in roles
        # 公司账号仅访问已确认归属、按基地范围准备的数据。
        return (
            bool(value["station_id"])
            and value["ownership_status"] == "CONFIRMED"
            and value["association"] == "BASE_CLIPPED"
        )

    def summary(value):
        return {key: deepcopy(value[key]) for key in SUMMARY_KEYS}

    def resource(request, dataset_id):
        principal, roles = actor(request)
        value = next((item for item in catalog() if item["dataset_id"] == dataset_id), None)
        if value is None or not allowed(principal, roles, value):
            fail()
        return value

    @app.get(prefix)
    def remote_catalog(request: Request):
        principal, roles = actor(request)
        return reply(
            request, {"items": [summary(item) for item in catalog() if allowed(principal, roles, item)]}
        )

    @app.get("/api/iot/admin/v1/screens/{slug}/remote-sensing")
    def base_remote_catalog(request: Request, slug: str):
        principal, roles = actor(request)
        if not station_for_dataset(principal.user, roles, slug):
            fail()
        return reply(
            request,
            {
                "items": [
                    summary(item)
                    for item in catalog()
                    if item["station_id"] == slug and allowed(principal, roles, item)
                ]
            },
        )

    @app.get(prefix + "/{dataset_id}")
    def remote_detail(request: Request, dataset_id: str):
        value = resource(request, dataset_id)
        return reply(
            request,
            summary(value)
            | {
                "image_url": f"{prefix}/{value['dataset_id']}/image",
                "features": deepcopy(value["features"]),
                "method": deepcopy(value["method"]),
            },
        )

    @app.get(prefix + "/{dataset_id}/image")
    def remote_image(request: Request, dataset_id: str):
        value = resource(request, dataset_id)
        path = DATA_ROOT / value["image_file"]
        if not path.is_file():
            fail(503, "REMOTE_IMAGE_UNAVAILABLE")
        return FileResponse(
            path,
            media_type="image/webp",
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )
