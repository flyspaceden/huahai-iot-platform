"""Real physical-channel commissioning monitor; never activates fish diagnosis or control."""

import re
from copy import deepcopy
from datetime import datetime
from math import isfinite
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Query, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .metadata_repository import MetadataRepositoryError, WriteCommand
from .models import SecurityAuditEvent, SystemRole
from .permission_context import has_function_grant
from .screens_channels import ScreenChannelReader, channel_observation
from .security import canonical_json_hash, token_hash, user_agent_hash

METRICS = {
    41201: ("water_temp", "水温", "℃"),
    41206: ("do", "溶解氧", "mg/L"),
    41202: ("ph", "水体pH", "—"),
    41204: ("ec", "水体EC", "μS/cm"),
    41207: ("tan", "氨氮", "mg/L"),
    41208: ("nitrite", "亚硝酸盐", "mg/L"),
    41209: ("algae", "蓝绿藻浓度", "cells/mL"),
}
PREFIX = "/api/iot/admin/v1/water-monitor"
MANAGERS = {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN}


class MonitorRule(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    metric_code: int
    channel_id: str
    minimum: float | None = None
    maximum: float | None = None
    duration_seconds: int = Field(default=60, ge=0, le=86400)
    recovery_seconds: int = Field(default=60, ge=0, le=86400)
    freshness_seconds: int = Field(default=120, ge=30, le=3600)
    max_gap_seconds: int = Field(default=90, ge=30, le=3600)
    min_samples: int = Field(default=2, ge=2, le=100)
    hysteresis: float = Field(default=0.1, ge=0)

    @model_validator(mode="after")
    def validate_rule(self):
        UUID(self.channel_id)
        if self.metric_code not in METRICS:
            raise ValueError("Unsupported water metric")
        if (
            self.minimum is not None
            and self.maximum is not None
            and self.minimum + self.hysteresis > self.maximum - self.hysteresis
        ):
            raise ValueError("Invalid recovery interval")
        return self


class MonitorConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    enabled: bool = True
    unit_name: str = Field(default="联调水桶", min_length=1, max_length=100)
    note: str = Field(default="真实探头联调；测量标定待核验", max_length=1000)
    rules: list[MonitorRule] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def unique_rules(self):
        if not self.unit_name.strip() or len({r.channel_id for r in self.rules}) != len(self.rules):
            raise ValueError("Empty name or duplicate channel")
        return self


def _time(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else None
    except (ValueError, AttributeError, TypeError):
        return None


def evaluate(config, previous, readings, now):
    """Deduplicate samples, preserve gaps and quality, and require timed recovery."""
    state = deepcopy(previous or {"channels": {}, "events": []})
    state.setdefault("channels", {})
    state.setdefault("events", [])
    output = []
    started = _time(config.get("configured_at"))
    for rule in config["rules"]:
        binding = rule["binding"]
        code = rule["metric_code"]
        metric_key, label, unit = METRICS[code]
        key = f"{binding['gateway_id']}:{binding['channel_id']}"
        # 旧配置唯一指标的状态继续沿用；保存新规则后自然使用通道身份，不回填历史事件。
        if metric_key in state["channels"] and sum(r["metric_code"] == code for r in config["rules"]) == 1:
            key = metric_key
        track = state["channels"].setdefault(key, {"history": []})
        row = readings.get(binding["channel_id"])
        at = _time(row.get("observed_at")) if row else None
        value = row.get("value") if row else None
        last = _time(track.get("last_at"))
        match = row and all(
            row.get(k) == binding[k]
            for k in ("gateway_id", "channel_id", "metric_code", "config_revision", "binding_revision")
        )
        usable = bool(
            match
            and row.get("source_type") == "DEVICE"
            and at
            and (started is None or at >= started)
            and at <= now
            and isinstance(value, (float, int))
            and not isinstance(value, bool)
            and isfinite(value)
            and row.get("quality") in ("GOOD", "SUSPECT")
            and not row.get("invalidated")
        )
        fresh = usable and (now - at).total_seconds() <= rule["freshness_seconds"]
        bounded = rule["minimum"] is not None or rule["maximum"] is not None
        status = "disabled" if not config["enabled"] else "normal"
        detail = "联调参考；标定状态另列"

        context_note = (
            f"联调阈值 {rule['minimum']}～{rule['maximum']} {unit}；配置说明：{config.get('note', '')}"
        )

        def event(kind, message, key=key, label=label, context=context_note, binding=binding):
            existing = next(
                (
                    e
                    for e in state["events"]
                    if e["key"] == key and e["kind"] == kind and e["status"] == "OPEN"
                ),
                None,
            )
            if not existing:
                state["events"].append(
                    {
                        "id": uuid4().hex,
                        "key": key,
                        "kind": kind,
                        "label": label,
                        "channel_id": binding["channel_id"],
                        "gateway_id": binding["gateway_id"],
                        "point_name": binding.get("point_name"),
                        "model_name": binding.get("model_name"),
                        "gateway_code": binding.get("gateway_code"),
                        "asset_id": binding.get("asset_id"),
                        "modbus_address": binding.get("modbus_address"),
                        "bus_id": binding.get("bus_id"),
                        "detail": message,
                        "status": "OPEN",
                        "first_seen_at": now.isoformat(),
                        "context": context,
                    }
                )

        def resolve(kind, key=key):
            for e in state["events"]:
                if e["key"] == key and e["kind"] == kind and e["status"] == "OPEN":
                    e.update(status="RESOLVED", resolved_at=now.isoformat())

        if config["enabled"] and not fresh:
            warming = (
                started is not None
                and (now - started).total_seconds() < rule["freshness_seconds"]
                and (at is None or at < started)
            )
            status = "waiting" if warming else "stale" if usable else "quality"
            detail = (
                "等待规则启用后的新样本"
                if warming
                else "数据过期／未收到新样本"
                if usable
                else "通道绑定、时间或读数质量待核对"
            )
            track.update(pending_since=None, normal_since=None, count=0, direction=None)
            if not warming:
                event("data", detail)
        elif fresh and config["enabled"]:
            resolve("data")
            if not bounded:
                status, detail = "unconfigured", "未设置联调阈值；展示真实读数与趋势"
            if last is None or at > last:
                gap = last is not None and (at - last).total_seconds() > rule["max_gap_seconds"]
                if gap:
                    track.update(pending_since=None, normal_since=None, count=0, direction=None)
                direction = (
                    "low"
                    if rule["minimum"] is not None and value < rule["minimum"]
                    else "high"
                    if rule["maximum"] is not None and value > rule["maximum"]
                    else None
                )
                opened = any(
                    e["key"] == key and e["kind"] == "range" and e["status"] == "OPEN"
                    for e in state["events"]
                )
                if bounded and direction:
                    if track.get("direction") != direction or not track.get("pending_since"):
                        track.update(pending_since=at.isoformat(), count=0, direction=direction)
                    track["count"] = track.get("count", 0) + 1
                    track["normal_since"] = None
                    elapsed = (at - _time(track["pending_since"])).total_seconds()
                    if track["count"] >= rule["min_samples"] and elapsed >= rule["duration_seconds"]:
                        event("range", "真实读数持续越过联调阈值；请复核探头与水样")
                    track["status"] = (
                        "breach"
                        if opened
                        or elapsed >= rule["duration_seconds"]
                        and track["count"] >= rule["min_samples"]
                        else "pending"
                    )
                elif bounded and opened:
                    safe = (rule["minimum"] is None or value >= rule["minimum"] + rule["hysteresis"]) and (
                        rule["maximum"] is None or value <= rule["maximum"] - rule["hysteresis"]
                    )
                    track.update(pending_since=None, count=0, direction=None)
                    if safe:
                        track["normal_since"] = track.get("normal_since") or at.isoformat()
                        if (at - _time(track["normal_since"])).total_seconds() >= rule["recovery_seconds"]:
                            resolve("range")
                            track["status"] = "normal"
                        else:
                            track["status"] = "recovering"
                    else:
                        track.update(normal_since=None, status="breach")
                else:
                    track.update(
                        pending_since=None,
                        count=0,
                        direction=None,
                        normal_since=None,
                        status="normal" if bounded else "unconfigured",
                    )
                track["last_at"] = at.isoformat()
                track["history"].append(
                    {"at": at.isoformat(), "value": value, "quality": row["quality"], "gap_before": gap}
                )
                track["history"] = track["history"][-120:]
            if bounded:
                status = track.get("status", "normal")
                detail = {
                    "pending": "读数越界，等待独立样本和持续时间确认",
                    "breach": "真实读数持续越过联调阈值；测量标定待核验",
                    "recovering": "读数已回到恢复范围，正在观察稳定性",
                    "normal": "当前读数未触发联调阈值",
                }.get(status, detail)
        output.append(
            {
                "key": key,
                "metric_key": metric_key,
                "label": label,
                "unit": unit,
                "value": value if usable else None,
                "observed_at": at.isoformat() if at else None,
                "quality": row.get("quality", "MISSING") if row else "MISSING",
                "calibration_state": row.get("calibration_state", "UNVERIFIED") if row else "UNVERIFIED",
                "status": status,
                "detail": detail,
                "rule": rule,
                "history": track["history"],
                "point_name": binding.get("point_name"),
                "model_name": binding.get("model_name"),
                "gateway_code": binding.get("gateway_code"),
                "modbus_address": binding.get("modbus_address"),
                "bus_id": binding.get("bus_id"),
                "gateway_id": binding["gateway_id"],
                "channel_id": binding["channel_id"],
                "asset_id": binding.get("asset_id"),
            }
        )
    state["events"] = state["events"][-100:]
    return state, output


class PostgresMonitorStore:
    def __init__(self, repo):
        self.repo = repo

    def call(self, station, capability, query, args, write=False, monitor_refresh=False):
        for attempt in range(3):
            try:
                return self.repo._protected_rpc(
                    capability,
                    query,
                    args,
                    write=write,
                    **({"monitor_refresh": True} if monitor_refresh else {}),
                    organization_id=station.organization_id,
                    station_id=station.station_id,
                )
            except MetadataRepositoryError as error:
                if error.reason_code != "SERIALIZATION_CONFLICT" or attempt == 2:
                    raise

    def read(self, station):
        return self.call(
            station, "station.read", "SELECT admin_rpc.water_monitor_read(%s::uuid)", (station.station_id,)
        )

    def save(self, station, expected, config, command):
        return self.call(
            station,
            "station.update",
            "SELECT admin_rpc.water_monitor_configure(%s::uuid,%s,%s,%s)",
            (station.station_id, expected, Jsonb(config), self.repo._command(command)),
            True,
        )

    def initialize(self, station):
        return self.call(
            station,
            "station.read",
            "SELECT admin_rpc.water_monitor_initialize(%s::uuid)",
            (station.station_id,),
            True,
            monitor_refresh=True,
        )

    def state(self, station, config_version, state_version, state):
        return self.call(
            station,
            "station.read",
            "SELECT admin_rpc.water_monitor_state(%s::uuid,%s,%s,%s)",
            (station.station_id, config_version, state_version, Jsonb(state)),
            True,
            monitor_refresh=True,
        )


def install_water_monitor_routes(
    app,
    *,
    repo,
    clock,
    authenticated_dependency,
    write_dependency,
    success,
    api_error,
    can_access_station,
    store=None,
    reader=None,
):
    if not hasattr(repo, "_protected_rpc") and store is None:
        return
    store = store or PostgresMonitorStore(repo)
    reader = reader or ScreenChannelReader(repo)

    def scope(principal, station_id):
        station = repo.get_station(station_id)
        organization = repo.get_organization(station.organization_id) if station else None

        def status(item):
            return getattr(getattr(item, "status", None), "value", getattr(item, "status", None))

        if (
            not station
            or status(station) != "ACTIVE"
            or not organization
            or status(organization) != "ACTIVE"
            or not can_access_station(principal.user, station)
        ):
            raise api_error(404, "RESOURCE_NOT_FOUND", "Station unavailable")
        if (
            getattr(getattr(station, "source_type", None), "value", getattr(station, "source_type", None))
            != "DEVICE"
        ):
            raise api_error(422, "DEVICE_STATION_REQUIRED", "Real commissioning requires a device station")
        return station

    def respond(request, value):
        response = success(request, value, status_code=200)
        response.headers["Cache-Control"] = "private, no-store"
        return response

    def snapshot(station):
        candidates = [c for c in reader.catalog(station) if c["metric_code"] in METRICS]
        for _ in range(3):
            current = store.read(station)
            if current["config"] is None and candidates:
                current = store.initialize(station)
            metrics = []
            if current["config"]:
                readings = {}
                for rule in current["config"]["rules"]:
                    binding = rule["binding"]
                    channel = next((c for c in candidates if c["channel_id"] == binding["channel_id"]), None)
                    if channel:
                        rows = reader.observations(channel["gateway_id"], channel["channel_id"], limit=1)
                        if rows:
                            value = channel_observation(rows[0], channel, station)
                            if value:
                                readings[channel["channel_id"]] = value
                state, metrics = evaluate(current["config"], current["state"], readings, clock())
                for metric in metrics:
                    channel = next(
                        (c for c in candidates if c["channel_id"] == metric["rule"]["channel_id"]), None
                    )
                    if channel:
                        for field in (
                            "point_name",
                            "model_name",
                            "modbus_address",
                            "bus_id",
                            "asset_id",
                            "gateway_code",
                        ):
                            metric[field] = channel.get(field)
                if state != current["state"]:
                    if not store.state(station, current["version"], current["state_version"], state):
                        continue
                    current["state"] = state
                    current["state_version"] += 1
            return {
                **current,
                "station_id": str(station.station_id),
                "source_type": "DEVICE",
                "data_truth": "FIELD_UNVERIFIED",
                "purpose": "COMMISSIONING",
                "candidates": candidates,
                "metrics": metrics,
                "checked_at": clock().isoformat(),
                "events": current["state"].get("events", []),
                "evaluation_mode": "ON_REFRESH",
                "poll_seconds": 15,
            }
        raise api_error(409, "VERSION_CONFLICT", "Reload monitoring state")

    def guarded(fn):
        try:
            return fn()
        except MetadataRepositoryError as e:
            raise api_error(e.status_code, e.reason_code, e.message) from e

    @app.get("/api/iot/admin/v1/screen-overview/water-monitor")
    @app.get(PREFIX)
    def read(request: Request, station_id: Annotated[UUID, Query()], principal=authenticated_dependency):
        station = scope(principal, str(station_id))
        return respond(request, guarded(lambda: snapshot(station)))

    @app.post(PREFIX + "/{station_id}/configure")
    def configure(request: Request, station_id: UUID, body: MonitorConfig, principal=write_dependency):
        station = scope(principal, str(station_id))
        if not (principal.user.roles & MANAGERS or has_function_grant(principal.user, station.organization_id)):
            raise api_error(403, "ROLE_FORBIDDEN", "Manager required")
        raw = request.headers.get("If-Match", "").strip('"')
        if not re.fullmatch(r"0|[1-9][0-9]{0,17}", raw):
            raise api_error(428, "VERSION_PRECONDITION_REQUIRED", "If-Match required")
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key or len(key) > 256:
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "Idempotency key required")
        channels = {c["channel_id"]: c for c in reader.catalog(station)}
        config = body.model_dump()
        config["configured_at"] = clock().isoformat()
        for rule in config["rules"]:
            channel = channels.get(rule["channel_id"])
            if (
                not channel
                or channel["metric_code"] != rule["metric_code"]
                or channel["unit"] != METRICS[rule["metric_code"]][2]
            ):
                raise api_error(
                    422, "CHANNEL_BINDING_INVALID", "Metric, unit and physical channel must match"
                )
            rule["binding"] = channel
        route = "water-monitor.configure|" + request.url.path
        payload = body.model_dump()
        command = WriteCommand(
            actor_id=principal.user.user_id,
            route_key=route,
            request_hash=canonical_json_hash(
                {"station_id": str(station_id), "version": int(raw), "body": payload}
            ),
            idempotency_key_hash=token_hash(key),
            audit_event=SecurityAuditEvent(
                event_id=uuid4().hex,
                trace_id=getattr(request.state, "trace_id", uuid4().hex),
                actor_hint=principal.user.user_id,
                action="water_monitor.configure",
                target_hint=str(station_id),
                result="SUCCESS",
                reason_code="WATER_MONITOR_CONFIGURED",
                occurred_at=clock(),
                organization_id=station.organization_id,
                station_id=station.station_id,
                remote_address=request.client.host if request.client else None,
                user_agent_hash=user_agent_hash(request.headers.get("user-agent")),
            ),
        )
        result = guarded(lambda: store.save(station, int(raw), config, command))
        return respond(request, result["value"])
