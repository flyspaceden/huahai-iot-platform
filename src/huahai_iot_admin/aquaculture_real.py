"""R1 configuration drafts and conservative readiness; no activation or ingest API."""

from __future__ import annotations

import re
from copy import deepcopy
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Query, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .metadata_repository import MetadataRepositoryError, WriteCommand
from .models import SecurityAuditEvent, SystemRole
from .permission_context import has_function_grant
from .security import canonical_json_hash, token_hash, user_agent_hash

PREFIX = "/api/iot/admin/v1/aquaculture-real"
MANAGERS = {SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN}


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class LiveRule(StrictBody):
    metric_code: int = Field(gt=0)
    sensor_id: str | None = None
    minimum: float | None = None
    maximum: float | None = None
    critical_minimum: float | None = None
    critical_maximum: float | None = None
    ideal_minimum: float | None = None
    ideal_maximum: float | None = None
    min_samples: int = Field(default=2, ge=2, le=100)
    duration_seconds: int = Field(default=300, ge=0, le=86400)
    recovery_seconds: int = Field(default=600, ge=0, le=86400)
    max_gap_seconds: int = Field(default=360, gt=0, le=86400)
    freshness_seconds: int = Field(default=450, gt=0, le=86400)
    hysteresis: float = Field(default=0.1, ge=0)
    standard_name: str = Field(default="", max_length=1000)
    standard_number: str = Field(default="", max_length=256)
    standard_clause: str = Field(default="", max_length=1000)
    standard_scope: str = Field(default="", max_length=2000)
    standard_url: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def valid_intervals(self):
        if self.sensor_id is not None:
            self.sensor_id = str(UUID(self.sensor_id))
        lo, hi = self.minimum, self.maximum
        if lo is None and hi is None:
            raise ValueError("At least one allowed boundary is required")
        if lo is not None and hi is not None and lo + self.hysteresis > hi - self.hysteresis:
            raise ValueError("Reversed or empty recovery interval")
        if self.critical_minimum is not None and (lo is None or self.critical_minimum >= lo):
            raise ValueError("Critical minimum must be below minimum")
        if self.critical_maximum is not None and (hi is None or self.critical_maximum <= hi):
            raise ValueError("Critical maximum must be above maximum")
        for value in (self.ideal_minimum, self.ideal_maximum):
            if value is not None and ((lo is not None and value < lo) or (hi is not None and value > hi)):
                raise ValueError("Ideal interval outside allowed boundaries")
        if (
            self.ideal_minimum is not None
            and self.ideal_maximum is not None
            and self.ideal_minimum > self.ideal_maximum
        ):
            raise ValueError("Reversed ideal interval")
        if self.standard_url and not re.match(r"^https?://[^\s]+$", self.standard_url):
            raise ValueError("Standard URL must be HTTP(S)")
        return self


class LiveConfigBody(StrictBody):
    unit_name: str = Field(min_length=1, max_length=256)
    species_name: str = Field(min_length=1, max_length=256)
    scientific_name: str = Field(default="", max_length=256)
    species_confirmed: bool = False
    growth_stage: str = Field(default="", max_length=256)
    batch_id: str | None = None
    responsible_note: str = Field(default="", max_length=2000)
    rules: list[LiveRule] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def validate_config(self):
        if not self.unit_name.strip() or not self.species_name.strip():
            raise ValueError("Unit and species names cannot be blank")
        if self.batch_id is not None:
            self.batch_id = str(UUID(self.batch_id))
        if len({r.metric_code for r in self.rules}) != len(self.rules):
            raise ValueError("Duplicate metric rule")
        return self


class LiveCreateBody(LiveConfigBody):
    station_id: str

    @model_validator(mode="after")
    def station_uuid(self):
        self.station_id = str(UUID(self.station_id))
        return self


def _block(code, field, message):
    return {"code": code, "field": field, "message": message}


def prepare_snapshot(snapshot, now=None):
    """Compute current qualification separately from stored configuration versions."""
    snapshot = deepcopy(snapshot)
    now = now or datetime.now(UTC)
    sensors = {}
    for sensor in snapshot["candidates"]["sensors"]:
        issues = []
        sensor["registration_source"] = sensor["source_type"]
        if sensor["registration_source"] == "TEST_GENERATOR":
            issues.append(
                _block(
                    "TEST_SENSOR_REGISTRATION", "registration_source", "当前属于测试登记，不能作为现场事实。"
                )
            )
        if sensor["status"] != "ACTIVE" or sensor.get("gateway_status") != "ACTIVE":
            issues.append(_block("SENSOR_NOT_ACTIVE", "status", "传感器或网关未启用。"))
        if sensor["calibration_status"] != "VERIFIED":
            issues.append(
                _block("CALIBRATION_NOT_VERIFIED", "calibration_status", "缺少有效且已核验的测量标定。")
            )
        due = sensor.get("calibration_due_at")
        try:
            due_at = datetime.fromisoformat(due.replace("Z", "+00:00")) if isinstance(due, str) else due
            valid_due = due_at is not None and due_at.tzinfo is not None and due_at > now
        except (ValueError, TypeError):
            valid_due = False
        if not valid_due:
            issues.append(_block("CALIBRATION_EXPIRED", "calibration_due_at", "标定有效期缺失或已过期。"))
        sensor["metadata_eligible"] = not issues
        issues.append(
            _block(
                "FIELD_OBSERVATION_UNVERIFIED",
                "observation",
                "尚无可信 DEVICE 观测入口证据；登记来源不代表实际观测来源。",
            )
        )
        sensor["eligible"] = False
        sensor["blockers"] = issues
        sensors[sensor["id"]] = sensor
    batches = {b["id"]: b for b in snapshot["candidates"]["batches"]}
    metric_names = {item["code"]: item["name"] for item in snapshot["candidates"]["metrics"]}
    standard_labels = {
        "standard_name": "标准名称",
        "standard_number": "标准编号",
        "standard_clause": "标准条款",
        "standard_scope": "适用范围",
        "standard_url": "标准链接",
    }
    for config in snapshot["configs"]:
        issues = [
            _block("DEVICE_INGRESS_NOT_VERIFIED", "ingress", "正式 DEVICE 入口尚未完成联调核验。"),
            _block("RULE_REVIEW_REQUIRED", "rules", "规则尚未经过独立审核，不能启用监测。"),
        ]
        if not config["species_confirmed"] or not config["scientific_name"].strip():
            issues.append(_block("SPECIES_NOT_CONFIRMED", "scientific_name", "请核实具体物种及学名。"))
        if not config["growth_stage"].strip():
            issues.append(_block("GROWTH_STAGE_REQUIRED", "growth_stage", "请填写生长阶段。"))
        if not config["responsible_note"].strip():
            issues.append(_block("RESPONSIBLE_REQUIRED", "responsible_note", "请填写负责人说明。"))
        batch = batches.get(config["batch_id"])
        if not batch:
            issues.append(_block("BATCH_REQUIRED", "batch_id", "请绑定本基地养殖批次。"))
        elif batch["status"] != "ACTIVE":
            issues.append(_block("BATCH_NOT_ACTIVE", "batch_id", "所选批次当前不是在养状态。"))
        if not config["rules"]:
            issues.append(_block("RULE_REQUIRED", "rules", "请至少配置一个指标。"))
        for index, rule in enumerate(config["rules"]):
            prefix = f"rules.{index}"
            metric_name = metric_names.get(rule["metric_code"], f"第{index + 1}项指标")
            sensor = sensors.get(rule["sensor_id"])
            if sensor is None:
                issues.append(
                    _block("SENSOR_REQUIRED", prefix + ".sensor_id", "请绑定本基地对应指标的传感器。")
                )
            else:
                for item in sensor["blockers"]:
                    issues.append(
                        {
                            **item,
                            "field": prefix + ".sensor_id",
                            "message": f"{metric_name}：{item['message']}",
                        }
                    )
            for field in (
                "standard_name",
                "standard_number",
                "standard_clause",
                "standard_scope",
                "standard_url",
            ):
                if not rule[field].strip():
                    issues.append(
                        _block(
                            "STANDARD_EVIDENCE_REQUIRED",
                            prefix + "." + field,
                            f"{metric_name}的{standard_labels[field]}尚未填写。",
                        )
                    )
        config["readiness"] = {"ready": False, "blockers": issues}
    snapshot["ingress"] = {"verified": False}
    snapshot["checked_at"] = now.isoformat()
    return snapshot


class PostgresAquacultureRealMixin:
    def aquaculture_real_available(self):
        # No module means 503 only for these routes; never a process-memory fallback.
        present = self._rpc(
            "SELECT to_regprocedure('admin_rpc.aquaculture_real_contract_status()') IS NOT NULL"
        )
        if not present:
            return False
        status = self._rpc("SELECT admin_rpc.aquaculture_real_contract_status()")
        return bool(status.get("applied") and status.get("force_rls") and status.get("no_direct_access"))

    def validate_aquaculture_real_contract(self):
        return self._rpc("SELECT admin_rpc.aquaculture_real_contract_status()")

    def aquaculture_real_snapshot(self, station_id):
        value = self._protected_rpc(
            "alert.read", "SELECT admin_rpc.aquaculture_real_snapshot(%s)", (str(station_id),)
        )
        return prepare_snapshot(value)

    def aquaculture_real_get(self, identifier):
        return self._protected_rpc(
            "alert.read", "SELECT admin_rpc.aquaculture_real_get(%s)", (str(identifier),)
        )

    def aquaculture_real_write(self, identifier, station, payload, version, command):
        return self._protected_rpc(
            "station.update",
            "SELECT admin_rpc.aquaculture_real_write(%s,%s,%s,%s,%s)",
            (str(identifier), station.station_id, Jsonb(payload), version, self._command(command)),
            organization_id=station.organization_id,
            station_id=station.station_id,
            write=True,
        )


def install_aquaculture_real_routes(
    app,
    *,
    repo,
    clock,
    authenticated_dependency,
    write_dependency,
    success,
    api_error,
    record_event,
    can_access_station,
):
    def available():
        if not hasattr(repo, "aquaculture_real_available") or not repo.aquaculture_real_available():
            raise api_error(503, "AQUACULTURE_REAL_UNAVAILABLE", "Real configuration storage is unavailable.")

    def scope(principal, station_id):
        station = repo.get_station(station_id)
        if station is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "Station not found.")
        if not can_access_station(principal.user, station):
            raise api_error(403, "SCOPE_FORBIDDEN", "Station outside assigned scope.")
        return station

    def command_for(request, principal, station, payload, identifier, version):
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key:
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key is required.")
        if len(key) > 256:
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", "Invalid idempotency key.")
        route = f"aquaculture-real.{request.method}|{request.url.path}"
        return WriteCommand(
            actor_id=principal.user.user_id,
            route_key=route,
            request_hash=canonical_json_hash(
                {"route": route, "body": payload, "version": version, "station_id": station.station_id}
            ),
            idempotency_key_hash=token_hash(key),
            audit_event=SecurityAuditEvent(
                event_id=uuid4().hex,
                trace_id=getattr(request.state, "trace_id", uuid4().hex),
                actor_hint=principal.user.user_id,
                action="aquaculture-real.write",
                target_hint=identifier,
                result="SUCCESS",
                reason_code="AQUACULTURE_REAL_DRAFT_SAVED",
                occurred_at=clock(),
                organization_id=station.organization_id,
                station_id=station.station_id,
                remote_address=request.client.host if request.client else None,
                user_agent_hash=user_agent_hash(request.headers.get("user-agent")),
            ),
        )

    @app.get(PREFIX)
    def listing(request: Request, station_id: Annotated[UUID, Query()], principal=authenticated_dependency):
        available()
        try:
            scope(principal, str(station_id))
            return success(request, repo.aquaculture_real_snapshot(str(station_id)), status_code=200)
        except MetadataRepositoryError as error:
            raise api_error(error.status_code, error.reason_code, error.message) from error

    def write(request, principal, identifier, station_id, payload, version):
        available()
        try:
            station = scope(principal, station_id)
            if not (principal.user.roles & MANAGERS or has_function_grant(principal.user, station.organization_id)):
                raise api_error(403, "ROLE_FORBIDDEN", "Administrator or explicit function grant required.")
            command = command_for(request, principal, station, payload, identifier, version)
            result = repo.aquaculture_real_write(identifier, station, payload, version, command)["value"]
            # Preserve the idempotent saved version, while readiness uses current qualification.
            snapshot = repo.aquaculture_real_snapshot(station_id)
            snapshot["configs"] = [result]
            response = success(
                request,
                prepare_snapshot(snapshot, clock())["configs"][0],
                status_code=201 if version is None else 200,
            )
            response.headers["ETag"] = f'"{result["version"]}"'
            return response
        except MetadataRepositoryError as error:
            record_event(
                request,
                action="aquaculture-real.write",
                result="CONFLICT" if error.status_code == 409 else "DENIED",
                reason_code=error.reason_code,
                actor_hint=principal.user.user_id,
                target_hint=identifier,
            )
            raise api_error(error.status_code, error.reason_code, error.message) from error

    @app.post(PREFIX)
    def create(request: Request, payload: LiveCreateBody, principal=write_dependency):
        body = payload.model_dump()
        station_id = body.pop("station_id")
        return write(request, principal, str(uuid4()), station_id, body, None)

    @app.patch(PREFIX + "/{config_id}")
    def update(config_id: UUID, request: Request, payload: LiveConfigBody, principal=write_dependency):
        available()
        matched = re.fullmatch(r'"?([1-9][0-9]*)"?', request.headers.get("If-Match", "").strip())
        if not matched:
            raise api_error(
                428 if "If-Match" not in request.headers else 400,
                "VERSION_PRECONDITION_REQUIRED",
                "A valid If-Match is required.",
            )
        try:
            current = repo.aquaculture_real_get(str(config_id))
        except MetadataRepositoryError as error:
            raise api_error(error.status_code, error.reason_code, error.message) from error
        if current is None:
            raise api_error(404, "RESOURCE_NOT_FOUND", "Configuration not found.")
        return write(
            request,
            principal,
            str(config_id),
            current["station_id"],
            payload.model_dump(),
            int(matched.group(1)),
        )
