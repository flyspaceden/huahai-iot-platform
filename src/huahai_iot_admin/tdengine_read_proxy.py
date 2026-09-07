"""Loopback-only fixed-operation reader for TDengine Community deployments.

The proxy process owns the database credential. Its callers can request only
validated telemetry reads; no endpoint accepts SQL or a destination URL.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import math
import os
import re
import threading
import urllib.error
import urllib.request
from dataclasses import asdict, fields
from typing import Annotated
from urllib.parse import urlencode, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request

from huahai_iot.database import TDengineQueryError
from huahai_iot.protocol import Quality, SourceType, TimeSource
from huahai_iot.repository import TelemetryRecord
from huahai_iot.runtime import read_secret_file

from .tdengine_repository import AdminTDengineRestQuery, AdminTelemetryRecord

_STATION = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$"
_MAX_BYTES = 8 * 1024 * 1024
_MAX_TIMESTAMP = 32_503_680_000


def _loopback_endpoint(endpoint: str) -> str:
    parsed = urlsplit(endpoint)
    try:
        valid = ipaddress.ip_address(parsed.hostname or "").is_loopback
        port = parsed.port
    except ValueError:
        valid, port = False, None
    if (
        not valid
        or parsed.scheme != "http"
        or not port
        or parsed.username
        or parsed.password
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("read proxy endpoint must be an HTTP loopback IP and port")
    return endpoint.rstrip("/")


def create_tdengine_read_proxy_app(*, query=None, token: str | None = None) -> FastAPI:
    """Uvicorn factory; systemd must bind this application to loopback only."""
    if token is None:
        token = read_secret_file(os.getenv("HUAI_READ_PROXY_TOKEN_FILE"), label="read proxy token")
    if not 32 <= len(token) <= 256 or any(c.isspace() for c in token):
        raise RuntimeError("invalid read proxy token")
    if query is None:
        endpoint = _loopback_endpoint(os.getenv("HUAI_TDENGINE_URL", "http://127.0.0.1:6041"))
        password = read_secret_file(os.getenv("HUAI_TDENGINE_PASSWORD_FILE"), label="TDengine password")
        query = AdminTDengineRestQuery(
            endpoint,
            auth=("root", password),
            database=os.getenv("HUAI_TDENGINE_DATABASE", "huahai_telemetry"),
            timeout_seconds=3,
        )
    semaphore = threading.BoundedSemaphore(4)

    def authorize(request: Request):
        authorization = request.headers.get("authorization", "")
        if not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
            raise HTTPException(401, detail="READ_PROXY_UNAUTHORIZED")
        allowed = {
            "/healthz": set(),
            "/latest": {"station_code", "metric_code"},
            "/series": {"station_code", "metric_code", "start_timestamp", "end_timestamp", "limit"},
        }.get(request.url.path, set())
        if any(
            key not in allowed or len(request.query_params.getlist(key)) != 1 for key in request.query_params
        ):
            raise HTTPException(422, detail="READ_PROXY_INVALID_PARAMETERS")

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, dependencies=[Depends(authorize)])
    app.state.query_slots = semaphore

    def invoke(operation):
        if not semaphore.acquire(blocking=False):
            raise HTTPException(503, detail="READ_PROXY_BUSY")
        try:
            return operation()
        except Exception as exc:
            raise HTTPException(503, detail="READ_PROXY_UNAVAILABLE") from exc
        finally:
            semaphore.release()

    @app.get("/healthz")
    def health():
        ready = invoke(query.is_ready)
        if ready is not True:
            raise HTTPException(503, detail="READ_PROXY_UNAVAILABLE")
        return {"ready": True}

    @app.get("/latest")
    def latest(
        station_code: Annotated[str, Query(pattern=_STATION, max_length=64)],
        metric_code: Annotated[int | None, Query(ge=40_000, le=99_999)] = None,
    ):
        records = invoke(lambda: query.admin_latest(station_code, metric_code))
        if len(records) > 10_000:
            raise HTTPException(503, detail="READ_PROXY_RESULT_TOO_LARGE")
        return {"data": [asdict(record) for record in records]}

    @app.get("/series")
    def series(
        station_code: Annotated[str, Query(pattern=_STATION, max_length=64)],
        start_timestamp: Annotated[int, Query(ge=0, le=_MAX_TIMESTAMP)],
        end_timestamp: Annotated[int, Query(ge=0, le=_MAX_TIMESTAMP)],
        metric_code: Annotated[int | None, Query(ge=40_000, le=99_999)] = None,
        limit: Annotated[int, Query(ge=1, le=1001)] = 1001,
    ):
        if not 0 < end_timestamp - start_timestamp <= 31 * 86400:
            raise HTTPException(422, detail="READ_PROXY_INVALID_TIME_RANGE")
        records = invoke(
            lambda: query.admin_series(
                station_code,
                metric_code,
                start_timestamp=start_timestamp,
                end_timestamp=end_timestamp,
                limit=limit,
            )
        )
        if len(records) > limit:
            raise HTTPException(503, detail="READ_PROXY_RESULT_TOO_LARGE")
        return {"data": [asdict(record) for record in records]}

    return app


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.URLError("redirect refused")


class AdminTDengineProxyQuery:
    """Credential-separated client implementing the admin query interface."""

    def __init__(self, endpoint: str, token: str, timeout_seconds: float = 5) -> None:
        self.endpoint = _loopback_endpoint(endpoint)
        if not 32 <= len(token) <= 256 or any(c.isspace() for c in token):
            raise ValueError("invalid read proxy token")
        if not 0 < timeout_seconds <= 30:
            raise ValueError("invalid read proxy timeout")
        self._token, self.timeout_seconds = token, timeout_seconds
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def _request(self, path: str, params: dict[str, object]):
        request = urllib.request.Request(
            self.endpoint + path + ("?" + urlencode(params) if params else ""),
            headers={"Authorization": f"Bearer {self._token}", "Accept": "application/json"},
        )
        try:
            with self._opener.open(request, timeout=self.timeout_seconds) as response:
                if response.status != 200:
                    raise ValueError("unexpected status")
                body = response.read(_MAX_BYTES + 1)
            if len(body) > _MAX_BYTES:
                raise ValueError("oversized response")
            value = json.loads(body)
            if not isinstance(value, dict):
                raise ValueError("invalid envelope")
            return value
        except Exception as exc:
            raise TDengineQueryError("TDengine read proxy unavailable", retryable=True) from exc

    @staticmethod
    def _params(station_code: str, metric_code: int | None) -> dict[str, object]:
        if not isinstance(station_code, str) or not re.fullmatch(_STATION, station_code):
            raise ValueError("invalid station code")
        params: dict[str, object] = {"station_code": station_code}
        if metric_code is not None:
            if type(metric_code) is not int or not 40_000 <= metric_code <= 99_999:
                raise ValueError("invalid metric code")
            params["metric_code"] = metric_code
        return params

    @staticmethod
    def _records(payload, *, station_code: str, metric_code: int | None, maximum: int):
        try:
            rows = payload.get("data")
            if not isinstance(rows, list) or len(rows) > maximum:
                raise ValueError("invalid rows")
            result = []
            for row in rows:
                if not isinstance(row, dict) or set(row) != {
                    field.name for field in fields(AdminTelemetryRecord)
                }:
                    raise ValueError("invalid record")
                telemetry = row["telemetry"]
                if not isinstance(telemetry, dict) or set(telemetry) != {
                    field.name for field in fields(TelemetryRecord)
                }:
                    raise ValueError("invalid telemetry")
                for name, value in telemetry.items():
                    if name in {"code", "timestamp", "received_at"}:
                        if type(value) is not int or value < 0 or value > _MAX_TIMESTAMP:
                            raise ValueError("invalid integer")
                    elif name == "value":
                        if type(value) not in (int, float) or not math.isfinite(value):
                            raise ValueError("invalid numeric value")
                    elif not isinstance(value, str) or len(value) > 512:
                        raise ValueError("invalid text")
                if telemetry["node_id"] != station_code or not 40_000 <= telemetry["code"] <= 99_999:
                    raise ValueError("wrong station or metric")
                if (
                    telemetry["source_type"] not in {item.value for item in SourceType}
                    or telemetry["quality"] not in {item.value for item in Quality}
                    or telemetry["time_source"] not in {item.value for item in TimeSource}
                    or not telemetry["telemetry_id"]
                    or not telemetry["trace_id"]
                ):
                    raise ValueError("invalid telemetry identity or classification")
                if metric_code is not None and telemetry["code"] != metric_code:
                    raise ValueError("wrong metric")
                for name in ("gateway_code", "sensor_code"):
                    if not isinstance(row[name], str) or not re.fullmatch(_STATION, row[name]):
                        raise ValueError("invalid device identity")
                result.append(AdminTelemetryRecord(**{**row, "telemetry": TelemetryRecord(**telemetry)}))
            return result
        except (TypeError, ValueError, KeyError) as exc:
            raise TDengineQueryError("TDengine read proxy returned invalid data", retryable=False) from exc

    def is_ready(self) -> bool:
        return self._request("/healthz", {}).get("ready") is True

    def admin_latest(self, station_code: str, metric_code: int | None):
        params = self._params(station_code, metric_code)
        return self._records(
            self._request("/latest", params),
            station_code=station_code,
            metric_code=metric_code,
            maximum=10_000,
        )

    def admin_series(
        self,
        station_code: str,
        metric_code: int | None,
        *,
        start_timestamp: int,
        end_timestamp: int,
        limit: int = 1001,
    ):
        params = self._params(station_code, metric_code)
        if (
            type(start_timestamp) is not int
            or type(end_timestamp) is not int
            or not 0 <= start_timestamp < end_timestamp <= _MAX_TIMESTAMP
            or end_timestamp - start_timestamp > 31 * 86400
            or type(limit) is not int
            or not 1 <= limit <= 1001
        ):
            raise ValueError("invalid series range or limit")
        params.update(start_timestamp=start_timestamp, end_timestamp=end_timestamp, limit=limit)
        return self._records(
            self._request("/series", params),
            station_code=station_code,
            metric_code=metric_code,
            maximum=limit,
        )
