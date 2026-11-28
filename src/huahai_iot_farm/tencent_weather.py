"""腾讯当前天气适配；凭据仅由后端注入，不读取旧工程或自动选取服务。"""

import json
import re
from collections import OrderedDict
from concurrent.futures import Future
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from math import isfinite
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

from huahai_iot.controlled_https_proxy import controlled_https_proxy_handler

from .coordinates import convert_point

ENDPOINT = "https://apis.map.qq.com/ws/weather/v1/"
SOURCE = {"code": "TENCENT_LOCATION", "name": "腾讯位置服务"}
CACHE_SECONDS = 300
# 地址只取天气接口自带的省/市/区（同老版确权小程序），不再调用配额很小的逆地址解析（用户决定 2026-11-26）。
# 同一片地方地址基本不变：地址结果缓存 6 小时。
ADDRESS_CACHE_SECONDS = 6 * 3600
ADDRESS_FAILURE_CACHE_SECONDS = 60
MAX_BYTES = 262144


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request_json(url, *, timeout):
    request = Request(url, headers={"Accept": "application/json"})
    with build_opener(controlled_https_proxy_handler(), _NoRedirect()).open(request, timeout=timeout) as response:
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("天气响应过大")
    return json.loads(data)


def _number(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("天气数值无效")
    number = float(value)
    if not isfinite(number):
        raise ValueError("天气数值无效")
    return number


def _failure(reason, state="ERROR"):
    return {"state": state, "reason_code": reason, "provider": dict(SOURCE), "current": None}


def _current(payload, received_at):
    if not isinstance(payload, dict):
        return _failure("WEATHER_RESPONSE_INVALID")
    code = payload.get("status")
    if isinstance(code, bool) or not isinstance(code, int):
        return _failure("WEATHER_RESPONSE_INVALID")
    if code in {110, 111, 112, 113, 190, 199, 301, 311}:
        return _failure("WEATHER_AUTH_UNAVAILABLE")
    if code in {120, 121}:
        return _failure("WEATHER_RATE_LIMITED")
    if code != 0:
        return _failure("WEATHER_PROVIDER_ERROR")
    result = payload.get("result")
    if not isinstance(result, dict):
        return _failure("WEATHER_RESPONSE_INVALID", "NO_DATA")
    rows = result.get("realtime")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return _failure("WEATHER_RESPONSE_INVALID", "NO_DATA")
    row = rows[0]
    try:
        infos = row["infos"]
        if not isinstance(infos, dict):
            raise ValueError("天气内容无效")
        temperature, humidity = _number(infos["temperature"]), _number(infos["humidity"])
        condition, raw_time = infos["weather"], row["update_time"]
        if not 0 <= humidity <= 100 or not isinstance(condition, str) or not condition.strip():
            raise ValueError("天气内容无效")
        if len(condition) > 100 or not isinstance(raw_time, str) or len(raw_time) > 40:
            raise ValueError("天气内容无效")
        if not re.match(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}", raw_time):
            raise ValueError("天气更新时间不完整")
        observed = datetime.fromisoformat(raw_time)
        if observed.tzinfo is None:
            observed = observed.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        if observed > received_at:
            raise ValueError("天气时间晚于读取时间")
    except (ValueError, TypeError, KeyError, OverflowError):
        return _failure("WEATHER_RESPONSE_INVALID", "NO_DATA")
    return {
        "state": "AVAILABLE",
        "reason_code": None,
        "provider": dict(SOURCE),
        "current": {
            "temperature_c": temperature,
            "humidity_pct": humidity,
            "condition_text": condition.strip(),
            "observed_at": observed.isoformat(),
        },
        "received_at": received_at.isoformat(),
    }


def _address(payload, received_at):
    if not isinstance(payload, dict) or type(payload.get("status")) is not int:
        return _failure("LOCATION_RESPONSE_INVALID")
    if payload["status"] != 0:
        return _failure("LOCATION_PROVIDER_UNAVAILABLE")
    result = payload.get("result")
    rows = result.get("realtime") if isinstance(result, dict) else None
    parts = rows[0] if isinstance(rows, list) and len(rows) == 1 else None
    if not isinstance(parts, dict):
        return _failure("LOCATION_RESPONSE_INVALID")
    # 天气接口只给到区县，没有街道；street 保留为空串，返回结构不变。
    address = {key: parts.get(key, "") for key in ("province", "city", "district")}
    address["street"] = ""
    if any(not isinstance(value, str) or len(value) > 100 for value in address.values()):
        return _failure("LOCATION_RESPONSE_INVALID")
    title = "".join(dict.fromkeys(value.strip() for value in address.values() if value.strip()))
    if not title:
        return _failure("LOCATION_RESPONSE_INVALID")
    return {"state": "AVAILABLE", "provider": dict(SOURCE), "address": address,
            "address_text": title, "received_at": received_at.isoformat()}


class TencentCurrentWeather:
    def __init__(self, *, key=None, transport=None, clock=None):
        if key is not None and (
            not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9-]{8,256}", key.strip())
        ):
            raise ValueError("天气凭据配置无效")
        self._key = key.strip() if key else None
        self._transport = transport or _request_json
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock, self._cache, self._pending = Lock(), OrderedDict(), {}

    @property
    def configured(self):
        return self._key is not None

    def get_current(self, *, organization_id, station_id, latitude, longitude, coordinate_system):
        return self._get_weather(
            kind="now",
            parser=_current,
            organization_id=organization_id,
            station_id=station_id,
            latitude=latitude,
            longitude=longitude,
            coordinate_system=coordinate_system,
        )

    def get_address(self, *, organization_id, user_id, latitude, longitude):
        # 用户确认（2026-11-25）：地址只是公开地理信息，同一约100米格子内所有人共用一条缓存，省腾讯逆地址解析配额；
        # 缓存键不含公司和用户，结果里也没有公司或用户信息。失败结果短缓存，配额用尽时不反复撞腾讯。
        # 2026-11-26 起改为读天气接口里的省/市/区，不再用逆地址解析。
        return self._get_weather(kind="address", parser=_address, organization_id="shared",
                                 station_id="address", latitude=latitude,
                                 longitude=longitude, coordinate_system="GCJ02",
                                 cache_seconds=ADDRESS_CACHE_SECONDS,
                                 failure_cache_seconds=ADDRESS_FAILURE_CACHE_SECONDS)

    def get_forecast(self, *, horizon_hours=24, **position):
        from .weather_forecast import empty_forecast, parse_hourly

        if type(horizon_hours) is not int or horizon_hours != 24:
            return empty_forecast("FORECAST_HORIZON_NOT_SUPPORTED", state="NOT_CONFIGURED")
        value = self._get_weather(kind="hours", parser=parse_hourly, **position)
        if "items" not in value:
            return {
                **empty_forecast(value.get("reason_code", "WEATHER_PROVIDER_ERROR"), state=value["state"]),
                "cache_state": value.get("cache_state"),
            }
        return value

    def _get_weather(
        self, *, kind, parser, organization_id, station_id, latitude, longitude, coordinate_system,
        cache_seconds=CACHE_SECONDS, failure_cache_seconds=0,
    ):
        if not self.configured:
            return _failure("WEATHER_PROVIDER_NOT_CONFIGURED", "NOT_CONFIGURED")
        if coordinate_system not in {"GCJ02", "WGS84"}:
            return _failure("COORDINATE_SYSTEM_UNCONFIRMED", "NOT_CONFIGURED")
        try:
            lat, lon = _number(latitude), _number(longitude)
            if not -90 <= lat <= 90 or not -180 <= lon <= 180:
                raise ValueError("基地位置无效")
            converted, _ = convert_point((lon, lat), coordinate_system, "GCJ02")
        except (ValueError, TypeError, OverflowError):
            return _failure("BASE_LOCATION_MISSING", "NOT_CONFIGURED")
        cache_key = str(organization_id), str(station_id), lat, lon, coordinate_system, kind
        with self._lock:
            cached = self._cache.get(cache_key)
            now = self._clock()
            if cached and cached[0] > now:
                self._cache.move_to_end(cache_key)
                return {**deepcopy(cached[1]), "cache_state": "FRESH_CACHE"}
            self._cache.pop(cache_key, None)
            waiting = self._pending.get(cache_key)
            owner = waiting is None
            if owner:
                waiting = self._pending[cache_key] = Future()
        if not owner:
            return deepcopy(waiting.result())
        try:
            query = urlencode(
                {
                    "key": self._key,
                    "location": f"{converted[1]:.6f},{converted[0]:.6f}",
                    "type": "now" if kind == "address" else kind,
                    "output": "json",
                }
            )
            payload = self._transport(ENDPOINT + "?" + query, timeout=8)
            value = parser(payload, self._clock())
        except HTTPError as error:
            value = _failure(
                "WEATHER_AUTH_UNAVAILABLE"
                if error.code in {401, 403}
                else "WEATHER_RATE_LIMITED"
                if error.code == 429
                else "WEATHER_PROVIDER_ERROR"
            )
        except TimeoutError:
            value = _failure("WEATHER_TIMEOUT")
        except URLError as error:
            value = _failure(
                "WEATHER_TIMEOUT" if isinstance(error.reason, TimeoutError) else "WEATHER_NETWORK_ERROR"
            )
        except (ValueError, TypeError, KeyError):
            value = _failure("WEATHER_RESPONSE_INVALID")
        except Exception:
            # 不把可能包含Key或完整请求地址的外部错误传入响应或日志。
            value = _failure("WEATHER_PROVIDER_ERROR")
        value["cache_state"] = "FETCHED" if value["state"] == "AVAILABLE" else "UNAVAILABLE"
        with self._lock:
            keep = cache_seconds if value["state"] == "AVAILABLE" else failure_cache_seconds
            if keep:
                self._cache[cache_key] = self._clock() + timedelta(seconds=keep), deepcopy(value)
                if len(self._cache) > 1024:
                    self._cache.popitem(last=False)
            self._pending.pop(cache_key, None)
            waiting.set_result(value)
        return deepcopy(value)
