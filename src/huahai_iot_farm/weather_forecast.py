"""腾讯逐小时预报规范化；实况、预报与未提供字段分别表达。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

PROVIDER = {"code": "TENCENT_LOCATION", "name": "腾讯位置服务"}
# 官方TencentLBS WebService资料：type=hours，未来24小时；本轮不扩为48小时。
REFERENCE = (
    "https://github.com/TencentLBS/tencentmap-webservice-skill/blob/main/references/api-location-weather.md"
)
UNPROVIDED = ["pressure_hpa", "rainfall_mm", "wind_speed_ms", "humidity_pct"]


def empty_forecast(reason, *, state="ERROR"):
    return {
        "state": state,
        "reason_code": reason,
        "provider": dict(PROVIDER),
        "horizon_hours": 24,
        "resolution": "HOURLY",
        "issued_at": None,
        "valid_from": None,
        "valid_until": None,
        "items": [],
        "missing_fields": list(UNPROVIDED),
        "coverage": None,
        "read_only": True,
    }


def _instant(value):
    if not isinstance(value, str) or len(value) > 40 or len(value) < 16:
        raise ValueError("预报时间不完整")
    at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return (at.replace(tzinfo=ZoneInfo("Asia/Shanghai")) if at.tzinfo is None else at).astimezone(UTC)


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)) or len(str(value)) > 32:
        raise ValueError("预报数值无效")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("预报数值无效") from exc
    if not result.is_finite() or not -100 <= result <= 100:
        raise ValueError("气温超出支持范围")
    return str(result)


def parse_hourly(payload, received_at):
    if received_at.tzinfo is None:
        raise ValueError("读取时间须包含时区")
    now = received_at.astimezone(UTC)
    if not isinstance(payload, dict) or type(payload.get("status")) is not int:
        return empty_forecast("WEATHER_RESPONSE_INVALID")
    code = payload["status"]
    if code in {110, 111, 112, 113, 190, 199, 301, 311}:
        return empty_forecast("WEATHER_AUTH_UNAVAILABLE")
    if code in {120, 121}:
        return empty_forecast("WEATHER_RATE_LIMITED")
    if code != 0:
        return empty_forecast("WEATHER_PROVIDER_ERROR")
    try:
        groups = payload["result"]["forecast_hours"]
        if not isinstance(groups, list) or len(groups) != 1 or not isinstance(groups[0], dict):
            raise ValueError("预报地点响应不明确")
        group = groups[0]
        issued = _instant(group["update_time"])
        if issued > now:
            raise ValueError("预报发布时间晚于读取时间")
        infos = group["infos"]
        if not isinstance(infos, list) or not infos or len(infos) > 96:
            raise ValueError("预报样本数量不正确")
        rows = {}
        for item in infos:
            at = _instant(item["hour"])
            info = item["info"]
            if not isinstance(info, dict):
                raise ValueError("预报内容无效")
            condition = info.get("weather")
            if not isinstance(condition, str) or not condition.strip() or len(condition) > 100:
                raise ValueError("预报天气无效")
            value = {
                "valid_at": at.isoformat(),
                "temperature_c": _number(info["temperature"]),
                "condition_text": condition.strip(),
                "issued_at": issued.isoformat(),
            }
            for key in ("wind_direction", "wind_power"):
                if key in info:
                    if not isinstance(info[key], str) or len(info[key]) > 100:
                        raise ValueError("风况字段无效")
                    value[key + "_text"] = info[key]
            if at in rows and rows[at] != value:
                raise ValueError("同一预报批次包含冲突时点")
            if now <= at <= now + timedelta(hours=24):
                rows[at] = value
        ordered = [rows[key] for key in sorted(rows)]
        if not ordered:
            return empty_forecast("WEATHER_FORECAST_NO_FUTURE_POINTS", state="NO_DATA")
    except (KeyError, ValueError, TypeError, OverflowError):
        return empty_forecast("WEATHER_FORECAST_RESPONSE_INVALID", state="NO_DATA")
    gaps = any(b - a > timedelta(hours=1) for a, b in zip(sorted(rows), sorted(rows)[1:], strict=False))
    full = len(ordered) >= 24 and not gaps
    return {
        "state": "AVAILABLE" if full else "PARTIAL",
        "reason_code": None if full else "FORECAST_COVERAGE_PARTIAL",
        "provider": dict(PROVIDER),
        "horizon_hours": 24,
        "resolution": "HOURLY",
        "issued_at": issued.isoformat(),
        "valid_from": ordered[0]["valid_at"],
        "valid_until": ordered[-1]["valid_at"],
        "items": ordered,
        "missing_fields": list(UNPROVIDED),
        "coverage": {
            "available_points": len(ordered),
            "requested_hours": 24,
            "has_gaps": gaps,
            "complete": full,
        },
        "received_at": now.isoformat(),
        "read_only": True,
    }


def for_station(station, provider=None, coordinate_proof=None, *, horizon_hours=24):
    from .weather import location_state, position_metadata

    if type(horizon_hours) is not int or horizon_hours != 24:
        return empty_forecast("FORECAST_HORIZON_NOT_SUPPORTED", state="NOT_CONFIGURED")
    state = location_state(station)
    if state != "CONFIGURED":
        return empty_forecast(
            "BASE_LOCATION_MISSING" if state == "LOCATION_MISSING" else "TEST_BASE_LOCATION",
            state="NOT_CONFIGURED",
        )
    if (
        provider is None
        or not getattr(provider, "configured", False)
        or not callable(getattr(provider, "get_forecast", None))
    ):
        return empty_forecast("WEATHER_PROVIDER_NOT_CONFIGURED", state="NOT_CONFIGURED")
    proof = coordinate_proof if isinstance(coordinate_proof, dict) else {}
    try:
        matches = (
            str(proof.get("organization_id")) == str(station["organization_id"])
            and str(proof.get("station_id")) == str(station["station_id"])
            and proof.get("coordinate_system") in {"GCJ02", "WGS84"}
            and not isinstance(proof.get("latitude"), bool)
            and not isinstance(proof.get("longitude"), bool)
            and float(proof["latitude"]) == float(station["latitude"])
            and float(proof["longitude"]) == float(station["longitude"])
        )
    except (KeyError, ValueError, TypeError, OverflowError):
        matches = False
    if not matches:
        return empty_forecast("COORDINATE_SYSTEM_UNCONFIRMED", state="NOT_CONFIGURED")
    forecast = provider.get_forecast(
        organization_id=station["organization_id"],
        station_id=station["station_id"],
        latitude=station["latitude"],
        longitude=station["longitude"],
        coordinate_system=proof["coordinate_system"],
        horizon_hours=24,
    )
    return {**forecast, **position_metadata(proof)}
