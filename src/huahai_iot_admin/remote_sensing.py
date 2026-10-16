"""只读遥感结果；影像、摘要和轮廓共用实时公司/基地权限。"""

import json
from copy import deepcopy
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

from fastapi import Request
from fastapi.responses import FileResponse

from huahai_iot import remote_sensing_store as store
from huahai_iot.remote_monitoring import job_id

from .models import SystemRole

DATA_ROOT = Path(__file__).with_name("data") / "remote_sensing"
LIVE_ROOT = store.LIVE_ROOT
SUMMARY_KEYS = (
    "job_id",
    "config_revision",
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
    "automatic_refresh",
    "last_checked_at",
    "next_check_at",
    "update_status",
    "update_message",
)


@lru_cache(maxsize=4)
def _datasets(seed_root, live_root, version):
    result = list(store.catalog(live_root, seed_root))
    for path in sorted(seed_root.glob("*.json")):
        if path.stem in store.SEEDS.values():
            continue
        value = json.loads(path.read_text(encoding="utf-8"))
        if (
            value["visibility"] not in {"PLATFORM_ONLY", "BASE"}
            or value["candidate_count"] != len(value["features"])
            or Path(value["image_file"]).name != value["image_file"]
        ):
            raise ValueError("Invalid additional remote dataset")
        result.append(value | {"_image_path": str(seed_root / value["image_file"])})
    return tuple(result)


def datasets():
    # 指针原子替换后自动读新一期；权限仍在每次请求核验。
    path = LIVE_ROOT / "current.json"
    if path.is_symlink():
        raise ValueError("Remote state must not be a symlink")
    meta = path.stat() if path.exists() else None
    live_version = (meta.st_ino, meta.st_mtime_ns, meta.st_size) if meta else None
    seed_version = tuple(
        (str(p), p.stat().st_ino, p.stat().st_mtime_ns, p.stat().st_size)
        for p in sorted(DATA_ROOT.glob("*.json"))
    )
    version = (live_version, seed_version)
    return _datasets(DATA_ROOT, LIVE_ROOT, version)


def install_remote_sensing_routes(
    app, *, actor, station_for_dataset, reply, fail, stations_for_jobs=lambda *_: (),
    boundary_store=None, can_edit=lambda *_: False, clock=lambda: datetime.now(UTC),
    channel_reader=None
):
    prefix = "/api/iot/admin/v1/remote-sensing"

    def catalog():
        try:
            return datasets()
        except (OSError, ValueError, KeyError, TypeError):
            fail(503, "REMOTE_DATA_UNAVAILABLE")

    def allowed(principal, roles, value, stations=None):
        if value["station_id"]:
            station = (
                stations.get(value["station_id"])
                if stations is not None
                else station_for_dataset(principal.user, roles, value["station_id"])
            )
            if not station:
                return False
            current = getattr(station, "remote_monitoring", None)
            if value.get("job_id"):
                if (
                    not current
                    or not current["enabled"]
                    or any(
                        value[key] != current[config_key]
                        for key, config_key in (
                            ("config_revision", "revision"),
                            ("bbox_wgs84", "bbox_wgs84"),
                            ("ownership_status", "ownership_status"),
                        )
                    )
                ):
                    return False
            elif current is not None:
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
        return {key: deepcopy(value.get(key)) for key in SUMMARY_KEYS}

    def jobs(principal, roles, stations, station_id=None):
        try:
            state = store.load_state(LIVE_ROOT)
        except (OSError, ValueError, KeyError, TypeError):
            fail(503, "REMOTE_DATA_UNAVAILABLE")
        result = []
        for station in stations.values():
            config = station.remote_monitoring
            if not config or not config["enabled"] or station_id and station.station_id != station_id:
                continue
            ident = job_id(station.station_id)
            row = state["regions"].get(ident) if state else None
            if row and row.get("config_revision") != config["revision"]:
                row = None
            pending = (
                config["ownership_status"] != "CONFIRMED" and SystemRole.PLATFORM_SUPER_ADMIN not in roles
            )
            result.append(
                {
                    "job_id": ident,
                    "station_id": station.station_id,
                    "config_revision": config["revision"],
                    "ownership_status": config["ownership_status"],
                    "status": "WAITING_OWNERSHIP" if pending else row["status"] if row else "QUEUED",
                    "message": "范围归属待平台确认，遥感结果仅管理员可见。"
                    if pending
                    else row["message"]
                    if row
                    else "监测范围已保存，后台已排队获取影像。",
                    "last_checked_at": row["checked_at"] if row else None,
                    "next_check_at": row["next_check_at"] if row else None,
                }
            )
        return result

    def resource(request, dataset_id, write=False):
        principal, roles = actor(request, write)
        value = next((item for item in catalog() if item["dataset_id"] == dataset_id), None)
        current = value is not None
        if value is None:
            try:
                value = store.load_dataset(dataset_id, LIVE_ROOT, DATA_ROOT)
            except (OSError, ValueError, KeyError, TypeError):
                fail()
        if value is None or not allowed(principal, roles, value):
            fail()
        if write and not current:
            fail(409, 'REMOTE_DATASET_CHANGED')
        return value, principal, roles

    from .pond_boundaries import MemoryPondStore
    from .remote_pond_routes import install_pond_routes

    boundary_store = boundary_store or MemoryPondStore()
    app.state.pond_boundary_store = boundary_store
    detail_extra = install_pond_routes(
        app, resource=resource, can_edit=can_edit, station_for=station_for_dataset,
        boundary_store=boundary_store, reply=reply, fail=fail,
        clock=clock, live_root=lambda: LIVE_ROOT,
        reader=channel_reader,
    )

    @app.get(prefix)
    def remote_catalog(request: Request):
        principal, roles = actor(request)
        stations = {s.station_id: s for s in stations_for_jobs(principal.user, roles)}
        return reply(
            request,
            {
                "items": [summary(item) for item in catalog() if allowed(principal, roles, item, stations)],
                "jobs": jobs(principal, roles, stations),
            },
        )

    @app.get("/api/iot/admin/v1/screens/{slug}/remote-sensing")
    def base_remote_catalog(request: Request, slug: str):
        principal, roles = actor(request)
        stations = {s.station_id: s for s in stations_for_jobs(principal.user, roles)}
        if slug not in stations:
            fail()
        return reply(
            request,
            {
                "items": [
                    summary(item)
                    for item in catalog()
                    if item["station_id"] == slug and allowed(principal, roles, item, stations)
                ],
                "jobs": jobs(principal, roles, stations, slug),
            },
        )

    @app.get(prefix + "/{dataset_id}")
    def remote_detail(request: Request, dataset_id: str):
        value, principal, roles = resource(request, dataset_id)
        return reply(
            request,
            summary(value)
            | detail_extra(value, principal, roles) | {
                "image_url": f"{prefix}/{value['dataset_id']}/image",
                "features": deepcopy(value["features"]),
                "water_quality": deepcopy(value.get("water_quality")),
                "method": deepcopy(value["method"]),
            },
        )

    @app.get(prefix + "/{dataset_id}/image")
    def remote_image(request: Request, dataset_id: str):
        value, _, _ = resource(request, dataset_id)
        path = Path(value["_image_path"])
        if not path.is_file():
            fail(503, "REMOTE_IMAGE_UNAVAILABLE")
        return FileResponse(
            path,
            media_type="image/webp",
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )
