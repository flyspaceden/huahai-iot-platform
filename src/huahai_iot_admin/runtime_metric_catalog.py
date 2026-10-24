"""受限目录读取与显式生产请求快照；不参与登录或全局指标治理。"""

from __future__ import annotations

import re
from collections.abc import Callable

from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from huahai_iot.metric_catalog import MetricCatalogError, MetricCatalogSnapshot, catalog_scope, load_snapshot

SOURCE_FAMILIES = ("WATER", "WEATHER_OBSERVED")
_FARM = re.compile(r"^/api/iot/farm/v1/organizations/[^/]+/(.+)$")
_ADMIN = "/api/iot/admin/v1/"


def _rows(value):
    if not isinstance(value, list):
        raise MetricCatalogError("METRIC_CATALOG_UNAVAILABLE")
    return value


def load_farm_metric_catalog(connection) -> MetricCatalogSnapshot:
    def read():
        row = connection.execute("SELECT iot.runtime_metric_catalog()").fetchone()
        return _rows(row["runtime_metric_catalog"] if isinstance(row, dict) else row[0] if row else None)

    return load_snapshot(read, supported_source_families=SOURCE_FAMILIES)


def load_admin_metric_catalog(repository) -> MetricCatalogSnapshot:
    return load_snapshot(
        lambda: _rows(repository._rpc("SELECT admin_rpc.runtime_metric_catalog()")),
        supported_source_families=SOURCE_FAMILIES,
    )


def catalog_surface(path: str) -> str | None:
    """只在解释指标的业务入口读取，身份、壳层和一般目录不依赖目录。"""
    if path.startswith(_ADMIN):
        tail = path[len(_ADMIN):]
        if tail.split("/", 1)[0] in {
            "sensor-model-templates", "sensor-documents", "sensor-document-batches",
            "sensor-document-extractions", "measurement-points",
            "sensor-initializations", "sensor-initialization-options",
        } or re.match(
            r"gateways/[^/]+/(configuration|diagnostic-reads|channel-telemetry|runtime-status)(/|$)", tail
        ):
            return "admin"
        return None
    match = _FARM.match(path)
    if not match:
        return None
    tail = match[1]
    head = tail.split("/", 1)[0]
    if head.startswith("alert-") or head in {
        "overview", "species-alert-standards", "production", "records", "batches",
        "collection", "collection-assets", "collection-installations", "collection-changes",
        "weather-source-options",
    }:
        return "farm"
    if re.match(
        r"units/[^/]+/(species-alerts|species-stage-changes|alert-rules|alert-plan|"
        r"source-intakes|workspace|daily-totals|point-bindings|telemetry|water-monitor|alerts)(/|$)", tail
    ) or re.match(r"stations/[^/]+/(weather-sources|weather-forecast|water-monitor|alerts)(/|$)", tail):
        return "farm"
    return None


class RuntimeMetricCatalogMiddleware:
    def __init__(self, app, *, admin_loader=None, farm_loader=None):
        self.app = app
        self.loaders = {"admin": admin_loader, "farm": farm_loader}

    async def __call__(self, scope, receive, send):
        surface = catalog_surface(scope.get("path", "")) if scope["type"] == "http" else None
        loader = self.loaders.get(surface)
        if loader is None:
            await self.app(scope, receive, send)
            return
        try:
            # 每个请求重新读取；异步任务和上个请求的ambient快照不能成为事实源。
            snapshot = await run_in_threadpool(loader)
            if not isinstance(snapshot, MetricCatalogSnapshot):
                raise MetricCatalogError("METRIC_CATALOG_SNAPSHOT_REQUIRED")
        except Exception:
            response = JSONResponse(
                {"error": {"reason_code": "METRIC_CATALOG_UNAVAILABLE",
                           "message": "指标目录暂时不可用，请稍后重试"}},
                status_code=503,
            )
            await response(scope, receive, send)
            return
        with catalog_scope(snapshot):
            await self.app(scope, receive, send)


def install_runtime_metric_catalog(
    app: FastAPI, *, admin_loader: Callable | None = None, farm_loader: Callable | None = None
) -> None:
    """仅真实装配显式调用；普通API工厂与内存测试保持既有默认行为。"""
    if getattr(app.state, "runtime_metric_catalog_installed", False):
        raise RuntimeError("runtime metric catalog middleware already installed")
    if admin_loader is None and farm_loader is None:
        raise ValueError("a canonical catalog loader is required")
    app.add_middleware(RuntimeMetricCatalogMiddleware, admin_loader=admin_loader, farm_loader=farm_loader)
    app.state.runtime_metric_catalog_installed = True
