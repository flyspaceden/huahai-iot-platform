"""基地监测配置：用户提交范围，修订与归属由服务器确认。"""

import math
from datetime import timezone
from uuid import UUID

UTC = timezone.utc  # noqa: UP017 -- root导入器使用系统Python 3.10。


def default_bbox(longitude, latitude):
    half_lat = 1000 / 111320
    half_lon = half_lat / math.cos(math.radians(latitude))
    return [
        round(longitude - half_lon, 7),
        round(latitude - half_lat, 7),
        round(longitude + half_lon, 7),
        round(latitude + half_lat, 7),
    ]


def validate_request(value, longitude, latitude):
    if not isinstance(value, dict) or set(value) != {"enabled", "bbox_wgs84", "ownership_status"}:
        raise ValueError("REMOTE_MONITORING_INVALID")
    if type(value["enabled"]) is not bool or value["ownership_status"] not in {"CONFIRMED", "UNCONFIRMED"}:
        raise ValueError("REMOTE_MONITORING_INVALID")
    bbox = value["bbox_wgs84"]
    if (
        not isinstance(bbox, (list, tuple))
        or len(bbox) != 4
        or any(type(n) not in (int, float) or not math.isfinite(n) for n in bbox)
    ):
        raise ValueError("REMOTE_RANGE_INVALID")
    west, south, east, north = bbox
    if not (-180 <= west < east <= 180 and -55 <= south < north <= 83):
        raise ValueError("REMOTE_RANGE_INVALID")
    width = (east - west) * 111320 * math.cos(math.radians((north + south) / 2))
    height = (north - south) * 111320
    if not (199 <= width <= 20001 and 199 <= height <= 20001):
        raise ValueError("REMOTE_RANGE_SIZE_INVALID")
    if (
        longitude is None
        or latitude is None
        or not (west <= longitude <= east and south <= latitude <= north)
    ):
        raise ValueError("REMOTE_LOCATION_OUTSIDE_RANGE")
    return {**value, "bbox_wgs84": list(bbox)}


def configure(value, previous, longitude, latitude, now, *, can_confirm=True):
    requested = validate_request(value, longitude, latitude)
    same_range = previous and previous["bbox_wgs84"] == requested["bbox_wgs84"]
    if (
        requested["ownership_status"] == "CONFIRMED"
        and not can_confirm
        and not (same_range and previous["ownership_status"] == "CONFIRMED")
    ):
        raise ValueError("REMOTE_CONFIRMATION_FORBIDDEN")
    if previous and all(previous[key] == requested[key] for key in requested):
        return previous.copy()
    return requested | {
        "revision": (previous["revision"] if previous else 0) + 1,
        "updated_at": now.astimezone(UTC).isoformat(),
    }


def job_id(station_id):
    return "base-" + UUID(station_id).hex


def validate_configuration(value, longitude, latitude):
    if (
        not isinstance(value, dict)
        or set(value) != {"enabled", "bbox_wgs84", "ownership_status", "revision", "updated_at"}
        or type(value["revision"]) is not int
        or not 1 <= value["revision"] <= 2_147_483_647
    ):
        raise ValueError("REMOTE_MONITORING_INVALID")
    validate_request(
        {k: value[k] for k in ("enabled", "bbox_wgs84", "ownership_status")}, longitude, latitude
    )
    from .remote_sensing_store import timestamp

    timestamp(value["updated_at"])
    return value
