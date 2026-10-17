"""基地天气读取边界；外部服务未选定前不生成观测或预报。"""

from math import isfinite

from .repository import fail, items


def _query(tx, station_id=None):
    station_acl, station_params = tx.scope_sql("station", "s")
    unit_acl, unit_params = tx.scope_sql("unit", "u")
    sql = f"""SELECT s.station_id,s.name,s.latitude,s.longitude,s.source_type,s.data_truth
 FROM iot.stations s WHERE s.organization_id=%s AND s.status='ACTIVE'
 AND (({station_acl}) OR EXISTS(SELECT 1 FROM farm.production_units u
 WHERE u.organization_id=s.organization_id AND u.station_id=s.station_id AND ({unit_acl})))"""
    params = [tx.org, *station_params, *unit_params]
    if station_id:
        sql += " AND s.station_id=%s"
        params.append(station_id)
    return sql, params


def location_state(station):
    if station.get("source_type") == "TEST_GENERATOR" or station.get("data_truth") == "TEST_ONLY":
        return "TEST_LOCATION"
    latitude, longitude = station.get("latitude"), station.get("longitude")
    if latitude is None or longitude is None or isinstance(latitude, bool) or isinstance(longitude, bool):
        return "LOCATION_MISSING"
    try:
        lat, lon = float(latitude), float(longitude)
        if isfinite(lat) and isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180:
            return "CONFIGURED"
    except (ValueError, TypeError, OverflowError):
        pass
    return "LOCATION_MISSING"


def stations(tx):
    tx.require("iot.weather.read")
    sql, params = _query(tx)
    page = tx.page(sql + " ORDER BY s.station_id", params, id_key="station_id")
    result = items(page)
    result["items"] = [
        {"station_id": row["station_id"], "name": row["name"], "location_state": location_state(row)}
        for row in page
    ]
    return result


def read(tx, station_id):
    tx.require("iot.weather.read")
    sql, params = _query(tx, station_id)
    station = tx.one(sql, params)
    if not station:
        fail()
    location = location_state(station)
    return {
        "station_id": station["station_id"],
        "station_name": station["name"],
        "state": "NOT_CONFIGURED",
        "reason_code": {
            "LOCATION_MISSING": "BASE_LOCATION_MISSING",
            "TEST_LOCATION": "TEST_BASE_LOCATION",
            "CONFIGURED": "WEATHER_PROVIDER_NOT_CONFIGURED",
        }[location],
        "location_state": location,
        "location_basis": "BASE_LOCATION",
        "provider": None,
        "current": None,
        "forecast": [],
        "read_only": True,
    }
