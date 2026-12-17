"""明确绑定的天气来源与不可变预报批次；transport仅由API在事务外调用。"""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from pydantic import Field, model_validator

from . import models as m
from . import weather
from .repository import FarmError, fail, serializable

PERMISSION = "iot.weather.configure"


class SourceSave(m.Command):
    expected_version: int = Field(strict=True, ge=0)
    provider: Literal["TENCENT_LOCATION"] | None = None
    observed_point_ids: list[UUID] = Field(default_factory=list, max_length=30)
    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def valid(self):
        if not self.provider and not self.observed_point_ids:
            raise ValueError("请明确选择预报来源或气象测点")
        if len(set(self.observed_point_ids)) != len(self.observed_point_ids):
            raise ValueError("气象测点不能重复")
        return self


class Refresh(m.Command):
    expected_version: int = Field(strict=True, ge=1)
    reason: str = Field(min_length=1, max_length=2000)


def require(tx):
    if not tx.is_company_permission_owner():
        tx.require(PERMISSION)


def configuration_target(tx, station_id):
    require(tx)
    row = tx.resource("station", station_id)
    if row.get("status", "ACTIVE") != "ACTIVE":
        fail()
    return {
        key: row.get(key)
        for key in ("station_id", "name", "latitude", "longitude", "source_type", "data_truth")
    } | {
        "organization_id": tx.org,
        "version": str(row["version"]) if row.get("version") is not None else None,
    }


def _source(tx, station_id, lock=False):
    return tx.one(
        "SELECT * FROM farm.alert_weather_sources WHERE organization_id=%s AND station_id=%s"
        + (" FOR UPDATE" if lock else ""),
        (tx.org, station_id),
    )


def _position(station):
    return {
        key: str(station.get(key))
        for key in ("organization_id", "station_id", "latitude", "longitude", "version")
    }


def lock_source(tx, station_id):
    tx.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"alert-weather:{tx.org}:{station_id}",)
    )


def write_source(tx, station_id, before, body, *, provider, proof, snapshot):
    """写一版来源：审计、当前行、历史。调用方已拿 lock_source；body 用 SourceSave 或 AutoSave。"""
    from .alert_rule_center import _audit

    if (before["version"] if before else 0) != body.expected_version:
        fail("VERSION_CONFLICT", "天气来源已有新版本，请重新读取", 409)
    record_id, revision, receipt = _audit(tx, "ALERT_WEATHER_SOURCE", before, body)
    row = tx.one(
        "INSERT INTO farm.alert_weather_sources(organization_id,station_id,version,provider,"
        "location_proof,station_snapshot,record_id,updated_by,observed_point_ids) "
        "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT(organization_id,station_id) DO UPDATE SET version=excluded.version,"
        "provider=excluded.provider,"
        "location_proof=excluded.location_proof,station_snapshot=excluded.station_snapshot,"
        "updated_by=excluded.updated_by,"
        "observed_point_ids=excluded.observed_point_ids,updated_at=now() RETURNING *",
        (
            tx.org,
            station_id,
            body.expected_version + 1,
            provider,
            Jsonb(serializable(proof)),
            Jsonb(snapshot),
            record_id,
            tx.actor,
            body.observed_point_ids,
        ),
    )
    tx.insert(
        "alert_weather_source_versions",
        {
            key: Jsonb(serializable(value))
            if key in {"location_proof", "station_snapshot"} and value is not None
            else value
            for key, value in row.items()
        }
        | {"revision_id": revision["revision_id"], "reason": body.reason},
    )
    return {**row, **receipt}


def save(tx, station_id, body, proof):
    station = configuration_target(tx, station_id)
    proof = proof if isinstance(proof, dict) else {}
    try:
        matches = (
            weather.location_state(station) == "CONFIGURED"
            and str(proof.get("organization_id")) == str(tx.org)
            and str(proof.get("station_id")) == str(station_id)
            and proof.get("coordinate_system") in {"GCJ02", "WGS84"}
            and not isinstance(proof.get("latitude"), bool)
            and not isinstance(proof.get("longitude"), bool)
            and float(proof["latitude"]) == float(station["latitude"])
            and float(proof["longitude"]) == float(station["longitude"])
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        matches = False
    safe_proof = (
        {
            key: proof[key]
            for key in ("organization_id", "station_id", "latitude", "longitude", "coordinate_system")
        }
        if matches
        else {}
    )
    if matches:
        metadata = weather.position_metadata(proof)
        safe_proof["basis"] = metadata["location_basis"]
        if metadata["location_basis"] == "REGIONAL_REFERENCE":
            safe_proof["not_field_location_proof"] = True
        for source_key, result_key in (("source", "location_source"), ("accuracy_m", "location_accuracy_m")):
            if result_key in metadata:
                safe_proof[source_key] = metadata[result_key]

    def apply():
        if body.provider and not matches:
            fail("DEPENDENCY_NOT_READY", "基地真实位置及坐标系证明尚未核实，不能绑定天气预报来源", 409)
        options = tx.one("SELECT farm.environment_source_point_options(%s) AS items", (station_id,))["items"]
        if not set(map(str, body.observed_point_ids)) <= {str(row["point_id"]) for row in options}:
            fail("VALIDATION_FAILED", "请选择本基地已接通的环境测点", 422)
        lock_source(tx, station_id)
        return write_source(
            tx,
            station_id,
            _source(tx, station_id, True),
            body,
            provider=body.provider,
            proof=safe_proof,
            snapshot=_position(station),
        )

    return tx.command(f"alert-weather-source:{station_id}", body, apply)


def _can_configure(tx, station_id):
    if not tx.is_company_permission_owner() and PERMISSION not in tx.permissions():
        return False
    try:
        tx.resource("station", station_id)
    except FarmError as exc:
        if exc.status in {403, 404}:
            return False
        raise
    return True


def source_options(tx):
    require(tx)
    scope, params = tx.scope_sql("station", "s")
    rows = tx.all(
        "SELECT s.station_id,s.name,coalesce(w.version,0) AS source_version FROM iot.stations s "
        "LEFT JOIN farm.alert_weather_sources w USING(organization_id,station_id) "
        f"WHERE s.organization_id=%s AND s.status='ACTIVE' AND ({scope}) ORDER BY s.name,s.station_id",
        [tx.org, *params],
    )
    return {"items": [{key: row[key] for key in ("station_id", "name", "source_version")} for row in rows]}


def sources(tx, station_id):
    can_read = "iot.weather.read" in tx.permissions()
    station = weather.target(tx, station_id) if can_read else configuration_target(tx, station_id)
    row = _source(tx, station_id)
    # 自动登记的测点全取下后，会留下既没有预报也没有测点的一行：算没配置
    valid = bool(
        row
        and (row["provider"] or row["observed_point_ids"])
        and row["station_snapshot"] == _position(station)
    )
    return {
        "station_id": station_id,
        "station_name": station["name"],
        "version": row["version"] if row else 0,
        "state": "CONFIGURED" if row and (valid or row["observed_point_ids"]) else "CONFIGURATION_REQUIRED",
        "point_options": tx.one("SELECT farm.environment_source_point_options(%s) AS items", (station_id,))[
            "items"
        ],
        "observed": {
            "state": "CONFIGURED" if row and row["observed_point_ids"] else "NOT_CONFIGURED",
            "point_ids": row["observed_point_ids"] if row else [],
            "items": [],
        },
        "forecast": {
            "state": "CONFIGURED" if valid and row["provider"] else "NOT_CONFIGURED",
            "provider": row["provider"] if row else None,
            "horizon_hours": 24,
            "batches": [],
            **weather.position_metadata(row.get("location_proof") if row else None),
        },
        "permissions": {"can_configure": _can_configure(tx, station_id), "can_read_weather": can_read},
        "issues": []
        if valid or (row and row["observed_point_ids"] and not row["provider"])
        else [{"reason_code": "WEATHER_SOURCE_NOT_CONFIGURED", "message": "天气来源或基地位置证明尚未配置"}],
    }


def forecast(tx, station_id, horizon_hours=24):
    station = weather.target(tx, station_id)
    if type(horizon_hours) is not int or horizon_hours != 24:
        fail("VALIDATION_FAILED", "本期预报仅支持24小时", 422)
    source = _source(tx, station_id)
    row = tx.one(
        "SELECT * FROM farm.alert_weather_batches WHERE organization_id=%s AND station_id=%s "
        "AND source_version=%s ORDER BY received_at DESC,batch_id DESC LIMIT 1",
        (tx.org, station_id, source["version"] if source else 0),
    )
    if not source or not source.get("provider") or source["station_snapshot"] != _position(station):
        state, reason = "CONFIGURATION_REQUIRED", "WEATHER_SOURCE_NOT_CONFIGURED"
    elif not row:
        state, reason = "NO_DATA", "FORECAST_NOT_REFRESHED"
    elif row["valid_until"] <= datetime.now(UTC):
        state, reason = "STALE", "FORECAST_EXPIRED"
    else:
        return {
            **row["payload"],
            **weather.position_metadata(source.get("location_proof")),
            "station_id": station_id,
            "batch_id": row["batch_id"],
            "source_version": source["version"],
        }
    return {
        "station_id": station_id,
        "state": state,
        "reason_code": reason,
        "horizon_hours": 24,
        "provider": source["provider"] if source else None,
        "issued_at": None,
        "valid_from": None,
        "valid_until": None,
        "items": [],
        "batch_id": None,
        "issues": [{"reason_code": reason, "message": "尚无当前有效的24小时天气预报"}],
        **weather.position_metadata(source.get("location_proof") if source else None),
    }


def prepare_refresh(tx, station_id, body):
    station = configuration_target(tx, station_id)
    source = _source(tx, station_id)

    def apply():
        if not source or not source.get("provider") or source["station_snapshot"] != _position(station):
            fail("DEPENDENCY_NOT_READY", "请先明确绑定天气预报来源及基地位置证明", 409)
        if source["version"] != body.expected_version:
            fail("VERSION_CONFLICT", "天气来源已有新版本，请重新读取", 409)
        return tx.insert(
            "alert_weather_refreshes",
            {
                "organization_id": tx.org,
                "request_id": uuid4(),
                "station_id": station_id,
                "source_version": source["version"],
                "status": "PENDING",
                "created_by": tx.actor,
                "station_snapshot": Jsonb(_position(station)),
                "reason": body.reason,
            },
        )

    request = tx.command(f"alert-weather-refresh:{station_id}", body, apply)
    return {"request": request, "station": station, "proof": source["location_proof"] if source else {}}


def _refresh_value(tx, value):
    if value is None or "iot.weather.read" in tx.permissions():
        return value
    # 配置回执只给就绪/批次元数据，独立配置权不读取预报事实。
    return {
        key: value[key]
        for key in (
            "state",
            "reason_code",
            "provider",
            "horizon_hours",
            "resolution",
            "issued_at",
            "valid_from",
            "valid_until",
            "batch_id",
            "coverage",
            "missing_fields",
        )
        if key in value
    } | {"items": [], "data_access": "METADATA_ONLY"}


def claim_refresh(tx, request_id):
    require(tx)
    row = tx.one(
        "SELECT * FROM farm.alert_weather_refreshes WHERE organization_id=%s AND request_id=%s FOR UPDATE",
        (tx.org, request_id),
    )
    if not row:
        fail()
    station = configuration_target(tx, row["station_id"])
    if row["status"] != "PENDING":
        return {**row, "response": _refresh_value(tx, row.get("response")), "claimed": False}
    source = _source(tx, row["station_id"])
    if (
        not source
        or source["version"] != row["source_version"]
        or row["station_snapshot"] != _position(station)
    ):
        tx.execute(
            "UPDATE farm.alert_weather_refreshes SET status='STALE',finished_at=now() "
            "WHERE organization_id=%s AND request_id=%s",
            (tx.org, request_id),
        )
        return {**row, "status": "STALE", "claimed": False}
    tx.execute(
        "UPDATE farm.alert_weather_refreshes SET status='FETCHING' "
        "WHERE organization_id=%s AND request_id=%s",
        (tx.org, request_id),
    )
    return {**row, "status": "FETCHING", "claimed": True}


def finish_refresh(tx, request_id, value):
    require(tx)
    request = tx.one(
        "SELECT * FROM farm.alert_weather_refreshes WHERE organization_id=%s AND request_id=%s FOR UPDATE",
        (tx.org, request_id),
    )
    if not request:
        fail()
    station = configuration_target(tx, request["station_id"])
    source = _source(tx, request["station_id"], True)
    if request["status"] != "FETCHING":
        return {
            "request_id": request_id,
            "status": request["status"],
            "forecast": _refresh_value(tx, request.get("response")),
        }
    if (
        not source
        or source["version"] != request["source_version"]
        or request["station_snapshot"] != _position(station)
    ):
        status, value = "STALE", {"state": "STALE", "reason_code": "WEATHER_SOURCE_CHANGED"}
    elif value.get("state") in {"AVAILABLE", "PARTIAL"} and value.get("items"):
        status = "COMPLETED"
        batch = tx.insert(
            "alert_weather_batches",
            {
                "organization_id": tx.org,
                "batch_id": uuid4(),
                "station_id": request["station_id"],
                "source_version": source["version"],
                "request_id": request_id,
                "provider": source["provider"],
                "issued_at": value["issued_at"],
                "valid_from": value["valid_from"],
                "valid_until": value["valid_until"],
                "payload": Jsonb(serializable(value)),
            },
        )
        value = {**value, "batch_id": batch["batch_id"]}
    else:
        status = "FAILED"
    tx.execute(
        "UPDATE farm.alert_weather_refreshes SET status=%s,response=%s,finished_at=now() "
        "WHERE organization_id=%s AND request_id=%s",
        (status, Jsonb(serializable(value)), tx.org, request_id),
    )
    return {"request_id": request_id, "status": status, "forecast": _refresh_value(tx, value)}


def inputs(tx, station_id, unit_id, now):
    value = forecast(tx, station_id)
    if value["state"] not in {"AVAILABLE", "PARTIAL"}:
        return []
    return [
        {
            "unit_id": unit_id,
            "metric_code": 41101,
            "value_text": item["temperature_c"],
            "source": "WEATHER_FORECAST",
            "input_source": "WEATHER_FORECAST",
            "source_type": "WEATHER_FORECAST",
            "quality": "GOOD",
            "calibration_state": "NOT_APPLICABLE",
            "current_source": True,
            "valid_at": item["valid_at"],
            "issued_at": item["issued_at"],
            "expires_at": value["valid_until"],
            "observed_at": item["valid_at"],
            "point_id": str(station_id),
            "channel_id": "FORECAST_AIR_TEMPERATURE",
            "forecast_batch_id": str(value["batch_id"]),
            "source_version": value["source_version"],
            "event_id": str(value["batch_id"]) + ":" + item["valid_at"],
        }
        for item in value["items"]
    ]


def replay_inputs(tx, station_id, unit_id, start_at, end_at, *, source_versions=None):
    tx.require('iot.weather.read')
    station = weather.target(tx, station_id)
    if source_versions is None:
        source = _source(tx, station_id)
        if not source or not source.get('provider') or source['station_snapshot'] != _position(station):
            return {'items': [], 'has_more': False}
        versions = [source['version']]
    else:
        if (not isinstance(source_versions, list) or len(source_versions) > 32
                or any(type(value) is not int or value < 1 for value in source_versions)):
            fail('VALIDATION_FAILED', '气象来源版本超出回放范围', 422)
        versions = source_versions
    batches = tx.all(
        'SELECT b.* FROM farm.alert_weather_batches b JOIN farm.alert_weather_source_versions v '
        'ON v.organization_id=b.organization_id AND v.station_id=b.station_id AND v.version=b.source_version '
        'WHERE b.organization_id=%s AND b.station_id=%s AND b.source_version=ANY(%s::bigint[]) '
        'AND b.issued_at<=%s AND b.valid_until>=%s ORDER BY b.issued_at,b.batch_id LIMIT 101',
        (tx.org, station_id, versions, end_at, start_at),
    )
    rows = []
    for batch in batches[:100]:
        for item in batch["payload"]["items"]:
            rows.append(
                {
                    "unit_id": unit_id,
                    "metric_code": 41101,
                    "value_text": item["temperature_c"],
                    "source": "WEATHER_FORECAST",
                    "input_source": "WEATHER_FORECAST",
                    "source_type": "WEATHER_FORECAST",
                    "quality": "GOOD",
                    "calibration_state": "NOT_APPLICABLE",
                    "current_source": True,
                    "valid_at": item["valid_at"],
                    "issued_at": item["issued_at"],
                    "expires_at": batch["valid_until"],
                    "observed_at": item["valid_at"],
                    "point_id": str(station_id),
                    "channel_id": "FORECAST_AIR_TEMPERATURE",
                    "forecast_batch_id": str(batch["batch_id"]),
                    "source_version": batch["source_version"],
                    "event_id": str(batch["batch_id"]) + ":" + item["valid_at"],
                }
            )
    return {"items": rows, "has_more": len(batches) > 100}
