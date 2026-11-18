"""基地天气授权边界；外部读取由事务外current处理。"""

from math import isfinite

from .repository import fail, items


def position_metadata(proof):
    proof = proof if isinstance(proof, dict) else {}
    regional = proof.get("basis") == "REGIONAL_REFERENCE" or proof.get("not_field_location_proof") is True
    result = {"location_basis": "REGIONAL_REFERENCE" if regional else "BASE_LOCATION"}
    source = proof.get("source")
    if isinstance(source, str) and source.strip():
        result["location_source"] = source.strip()
    accuracy = proof.get("accuracy_m")
    if not isinstance(accuracy, bool) and isinstance(accuracy, (int, float)):
        if isfinite(accuracy) and accuracy >= 0:
            result["location_accuracy_m"] = accuracy
    return result


def _query(tx, station_id=None):
    station_acl, station_params = tx.scope_sql("station", "s")
    unit_acl, unit_params = tx.scope_sql("unit", "u")
    sql = f"""SELECT s.organization_id,s.station_id,s.name,s.latitude,s.longitude,s.source_type,s.data_truth,
 to_jsonb(s)->>'version' AS version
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


def target(tx, station_id):
    tx.require("iot.weather.read")
    sql, params = _query(tx, station_id)
    station = tx.one(sql, params)
    if not station:
        fail()
    return {**station, "organization_id": tx.org}


def current(station, provider=None, coordinate_proof=None):
    location = location_state(station)
    response = {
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
    if location != "CONFIGURED" or provider is None or not provider.configured:
        return response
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
    except (TypeError, ValueError, KeyError, OverflowError):
        matches = False
    if not matches:
        return {**response, "reason_code": "COORDINATE_SYSTEM_UNCONFIRMED"}
    weather = provider.get_current(
        organization_id=station["organization_id"],
        station_id=station["station_id"],
        latitude=station["latitude"],
        longitude=station["longitude"],
        coordinate_system=proof["coordinate_system"],
    )
    return {**response, **weather, **position_metadata(proof)}


def read(tx, station_id):
    return current(target(tx, station_id))
