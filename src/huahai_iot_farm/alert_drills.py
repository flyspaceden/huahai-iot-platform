"""显式本地智能预警演练：服务端清单、测试输入与只读持久事件；生产API不安装。"""

import os
import stat
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ConfigDict, Field, field_validator, model_validator

from huahai_iot.metric_catalog import current_snapshot

from . import alert_presentation, models, point_profiles, pond_alerts
from . import alert_rule_center as center
from .repository import digest, fail, serializable

CAPABILITY = "LOCAL_RULE_DRILL_READONLY"
POLICY = dict.fromkeys(
    ("writes_formal_events", "sends_wechat", "plays_sound", "allows_mute", "controls_devices", "diagnosis"),
    False,
)
LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


class FrozenInput(models.Input):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)


class RulePin(FrozenInput):
    rule_id: UUID
    active_version: int = Field(strict=True, ge=1)
    definition_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class DrillManifest(FrozenInput):
    schema_version: int = Field(strict=True, ge=1, le=1)
    run_id: UUID
    organization_id: UUID
    station_id: UUID
    unit_id: UUID
    point_ids: tuple[UUID, ...] = Field(min_length=1, max_length=8)
    rules: tuple[RulePin, ...] = Field(min_length=1, max_length=5)
    started_at: datetime

    @field_validator("started_at")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("演练时间必须包含时区")
        return value

    @model_validator(mode="after")
    def unique(self):
        if len(set(self.point_ids)) != len(self.point_ids) or len({r.rule_id for r in self.rules}) != len(
            self.rules
        ):
            raise ValueError("演练测点或规则不能重复")
        return self

    @property
    def marker(self):
        return f"RULE_DRILL:{self.run_id}"


class DrillSample(FrozenInput):
    event_id: UUID
    point_id: UUID
    channel_id: str = Field(min_length=1, max_length=100)
    metric_code: int = Field(strict=True, gt=0)
    value_text: models.ReferenceNumber
    observed_at: datetime
    source_type: Literal["TEST_GENERATOR"]
    test_only: bool = Field(strict=True)

    @field_validator("test_only")
    @classmethod
    def only_test(cls, value):
        if value is not True:
            raise ValueError("只接受明确的测试来源")
        return value

    @field_validator("observed_at")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("合成采样时间必须包含时区")
        return value


class DrillStep(models.Command, FrozenInput):
    step_index: int = Field(strict=True, ge=0, le=100)
    label: str = Field(min_length=1, max_length=100)
    evaluated_at: datetime
    samples: tuple[DrillSample, ...] = Field(max_length=2000)

    @field_validator("evaluated_at")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("演练时间必须包含时区")
        return value

    @model_validator(mode="after")
    def unique(self):
        if len({s.event_id for s in self.samples}) != len(self.samples):
            raise ValueError("同一步的合成采样编号不能重复")
        if any(s.observed_at > self.evaluated_at for s in self.samples):
            raise ValueError("不能使用虚拟评价时间之后的采样")
        return self


def _validated(model, value):
    # 再验证服务端对象，拒绝通过model_construct/model_copy绕过严格标记。
    return model.model_validate(value.model_dump(mode="json") if isinstance(value, model) else value)


def authorize(tx, manifest, *, execute=False):
    if str(tx.org) != str(manifest.organization_id):
        fail()
    tx.membership()
    tx.require("iot.alerts.read")
    tx.require("iot.alert_simulations.read")
    if execute:
        tx.require("iot.alert_simulations.run")
        tx.require("iot.telemetry.read")
    unit = tx.resource("unit", manifest.unit_id)
    if str(unit["station_id"]) != str(manifest.station_id) or unit["unit_type"] != "POND":
        fail()
    truth = tx.one(
        "SELECT o.source_type AS company_source,o.data_truth AS company_truth,"
        "o.truth_label AS company_marker,"
        "s.source_type AS station_source,s.data_truth AS station_truth,s.truth_label AS station_marker,"
        "s.name AS base_name,s.status AS station_status FROM iot.organizations o JOIN iot.stations s "
        "USING(organization_id) WHERE o.organization_id=%s AND s.station_id=%s AND o.status='ACTIVE'",
        (tx.org, manifest.station_id),
    )
    if (
        not truth
        or unit["status"] != "ACTIVE"
        or truth["station_status"] != "ACTIVE"
        or any(
            truth[key] != expected
            for key, expected in {
                "company_source": "TEST_GENERATOR",
                "company_truth": "TEST_ONLY",
                "station_source": "TEST_GENERATOR",
                "station_truth": "TEST_ONLY",
                "company_marker": manifest.marker,
                "station_marker": manifest.marker,
            }.items()
        )
    ):
        fail("RESOURCE_NOT_FOUND", "仅允许本轮独立合成公司与基地", 404)
    points = tx.all(
        "SELECT point_id FROM iot.measurement_points WHERE station_id=%s AND point_id=ANY(%s::uuid[])",
        (manifest.station_id, list(manifest.point_ids)),
    )
    if {str(row["point_id"]) for row in points} != set(map(str, manifest.point_ids)):
        fail("RESOURCE_NOT_FOUND", "演练测点不属于本轮合成基地", 404)
    rules = []
    for pin in manifest.rules:
        row = tx.one(
            "SELECT * FROM farm.company_alert_rules WHERE organization_id=%s AND rule_id=%s",
            (tx.org, pin.rule_id),
        )
        if (
            not row
            or row["status"] != "ENABLED"
            or row["active_version"] != pin.active_version
            or digest(row["active_definition"]) != pin.definition_hash
        ):
            fail("VERSION_CONFLICT", "演练方案已变化，请停止本轮演练", 409)
        definition = row["active_definition"]
        if list(map(str, definition["unit_ids"])) != [str(manifest.unit_id)] or any(
            leaf["source"] != "WATER" for leaf in center.leaves(definition["condition"])
        ):
            fail("VALIDATION_FAILED", "本轮只允许单塘水质规则", 422)
        rules.append(row)
    return {**unit, "base_name": truth["base_name"], "station_status": truth["station_status"]}, rules


@dataclass(frozen=True)
class DrillContext:
    manifest: DrillManifest
    step: DrillStep
    unit: dict
    rules: list
    rows: list

    def metadata(self):
        return {
            "run_id": str(self.manifest.run_id),
            "step_id": str(self.step.client_command_id),
            "step_index": self.step.step_index,
            "label": self.step.label,
            "evaluated_at": self.step.evaluated_at.isoformat(),
            "input_hash": digest(self.step.model_dump(mode="json")["samples"]),
        }

    def inputs(self, first, last):
        return [dict(row) for row in self.rows if first <= row["observed_at"] <= last]


def _states(tx, manifest, *, lock=False):
    return tx.all(
        "SELECT * FROM farm.company_alert_rule_states WHERE organization_id=%s AND unit_id=%s "
        "AND test_only ORDER BY rule_id" + (" FOR UPDATE" if lock else ""),
        (tx.org, manifest.unit_id),
    )


def _metadata(row, manifest):
    result = row.get("result")
    value = result.get("drill") if isinstance(result, dict) else None
    if (
        not isinstance(value, dict)
        or value.get("run_id") != str(manifest.run_id)
        or type(value.get("step_index")) is not int
        or not isinstance(value.get("label"), str)
        or not isinstance(value.get("step_id"), str)
        or not isinstance(value.get("evaluated_at"), str)
    ):
        fail("DEPENDENCY_NOT_READY", "演练状态依据不完整，已停止读取", 409)
    try:
        UUID(value["step_id"])
        if pond_alerts.instant(value["evaluated_at"]) != pond_alerts.instant(row["evaluated_at"]):
            raise ValueError()
    except (ValueError, TypeError):
        fail("DEPENDENCY_NOT_READY", "演练步骤时间依据不完整", 409)
    return value


def _check_states(rows, manifest):
    pins = {str(pin.rule_id): pin for pin in manifest.rules}
    if len(rows) != len(pins):
        fail("DEPENDENCY_NOT_READY", "演练状态不完整，已停止读取", 409)
    for row in rows:
        pin = pins.get(str(row["rule_id"]))
        if (
            not pin
            or row.get("test_only") is not True
            or row["rule_version"] != pin.active_version
            or str(row["unit_id"]) != str(manifest.unit_id)
        ):
            fail("DEPENDENCY_NOT_READY", "演练状态归属不匹配", 409)
        _metadata(row, manifest)
        if (
            not isinstance(row.get("state"), dict)
            or not isinstance(row["result"].get("truth"), str)
            or row["result"].get("truth") not in {"TRUE", "FALSE", "UNKNOWN"}
            or type(row["state"].get("active", False)) is not bool
            or not isinstance(row["result"].get("missing", []), list)
            or any(not isinstance(value, str) for value in row["result"].get("missing", []))
        ):
            fail("DEPENDENCY_NOT_READY", "演练评价状态不完整", 409)
        if row["state"].get("drill") != _metadata(row, manifest):
            fail("DEPENDENCY_NOT_READY", "演练状态与判断依据不一致", 409)
    if len({digest(_metadata(row, manifest)) for row in rows}) != 1:
        fail("DEPENDENCY_NOT_READY", "演练步骤不一致，已停止读取", 409)


def execute(tx, manifest, step, evaluate):
    manifest, step = _validated(DrillManifest, manifest), _validated(DrillStep, step)
    center._lock(tx)
    unit, rules = authorize(tx, manifest, execute=True)
    if not manifest.started_at <= step.evaluated_at <= manifest.started_at + timedelta(hours=1):
        fail("VALIDATION_FAILED", "演练虚拟时钟超出本轮一小时范围", 422)
    if any(rule["effective_at"] > step.evaluated_at for rule in rules):
        fail("VALIDATION_FAILED", "演练不能早于规则实际启用时间", 422)
    codes = {
        leaf["metric_code"]
        for rule in rules
        for leaf in center.leaves(rule["active_definition"]["condition"])
    }
    if any(s.point_id not in manifest.point_ids or s.metric_code not in codes for s in step.samples):
        fail("VALIDATION_FAILED", "合成采样超出本轮测点或指标范围", 422)

    def apply():
        states = _states(tx, manifest, lock=True)
        if states:
            _check_states(states, manifest)
            previous = _metadata(states[0], manifest)
            if step.step_index != previous["step_index"] + 1 or step.evaluated_at <= pond_alerts.instant(
                previous["evaluated_at"]
            ):
                fail("VERSION_CONFLICT", "演练步骤或虚拟时间不连续，禁止自动重跑", 409)
        elif step.step_index != 0:
            fail("VERSION_CONFLICT", "演练必须从首步开始", 409)
        raw = []
        for sample in step.samples:
            binding = current_snapshot().get(sample.metric_code)
            if binding is None or current_snapshot().get_metric(sample.metric_code) is None:
                fail("DEPENDENCY_NOT_READY", "合成指标尚未可执行", 409)
            raw.append(
                {
                    **sample.model_dump(),
                    "point_id": str(sample.point_id),
                    "event_id": str(sample.event_id),
                    "unit_id": str(manifest.unit_id),
                    "station_id": str(manifest.station_id),
                    "unit": binding.definition.unit,
                    "source": "WATER",
                    "input_source": "WATER",
                    "value": sample.value_text,
                    "quality": "GOOD",
                    "calibration_state": "VERIFIED",
                    "data_truth": "TEST_ONLY",
                    "current_source": True,
                    "metric_binding": binding.freeze(),
                }
            )
        rows = point_profiles.project_inputs(tx, manifest.unit_id, raw)
        context = DrillContext(manifest, step, unit, rules, rows)
        result = evaluate(context)
        return {
            **result,
            "run_id": str(manifest.run_id),
            "unit_id": str(manifest.unit_id),
            "phase": context.metadata(),
        }

    # 权限、公司、塘、规则版本在命令回执重放前已重新验证。
    return tx.command(f"alert-drill-step:{manifest.run_id}", step, apply)


EVENT_FIELDS = (
    "unit_id",
    "station_id",
    "base_name",
    "pond_code",
    "pond_name",
    "alert_type",
    "severity",
    "status",
    "metric_label",
    "value",
    "unit",
    "threshold_text",
    "triggered_at",
    "observed_at",
    "recovered_at",
    "source_type",
    "test_only",
)


def read(tx, manifest):
    manifest = _validated(DrillManifest, manifest)
    unit, rules = authorize(tx, manifest)
    states = _states(tx, manifest)
    if not states:
        fail()
    _check_states(states, manifest)
    phase = _metadata(states[0], manifest)
    pins = {str(pin.rule_id): pin for pin in manifest.rules}
    events = tx.all(
        "SELECT * FROM farm.pond_alert_events WHERE organization_id=%s AND test_only "
        "AND evidence->'drill'->>'run_id'=%s ORDER BY triggered_at,event_id LIMIT 201",
        (tx.org, str(manifest.run_id)),
    )
    if len(events) > 200:
        fail("DEPENDENCY_NOT_READY", "演练事件超出当前读取上限", 409)
    items = []
    for event in events:
        pin = pins.get(str(event["rule_id"]))
        if (
            not pin
            or event["rule_version"] != pin.active_version
            or str(event["unit_id"]) != str(manifest.unit_id)
            or str(event["station_id"]) != str(manifest.station_id)
            or event["source_type"] != "TEST_GENERATOR"
            or event["test_only"] is not True
            or event["alert_type"] != "RULE"
        ):
            fail("DEPENDENCY_NOT_READY", "演练事件依据不完整，已停止读取", 409)
        item = {key: event.get(key) for key in EVENT_FIELDS}
        item.update(
            alert_id="drill:" + digest([str(manifest.run_id), str(event["event_id"])]),
            type_label="组合条件演练",
            read_only=True,
            muted=False,
            show_base_name=False,
        )
        item["location_label"] = alert_presentation.location_label(item, False)
        items.append(item)
    titles = {str(rule["rule_id"]): rule["active_definition"]["title"] for rule in rules}
    return {
        "capability": CAPABILITY,
        "mode": "RULE_DRILL",
        "test_only": True,
        "run_id": str(manifest.run_id),
        "organization_id": str(manifest.organization_id),
        "synthetic_clock": True,
        "as_of": phase["evaluated_at"],
        "phase": {key: phase[key] for key in ("step_id", "step_index", "label", "evaluated_at")},
        "policy": dict(POLICY),
        "items": items,
        "rules": [
            {
                "rule_id": row["rule_id"],
                "title": titles[str(row["rule_id"])],
                "rule_version": row["rule_version"],
                "truth": row["result"]["truth"],
                "active": row["state"].get("active", False),
                "missing": row["result"].get("missing", []),
                "evaluated_at": row["evaluated_at"],
            }
            for row in states
        ],
        "location_context": {"single_base": True, "base_count": 1, "base_name": unit["base_name"]},
        "has_more": False,
        "read_only": True,
    }


def load_manifest(directory: Path, run_id: UUID):
    # 固定目录fd和O_NOFOLLOW避免清单路径替换成链接；不读取任意客户端文件名。
    directory_fd = None
    try:
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        directory_stat = os.fstat(directory_fd)
        if directory_stat.st_uid != os.geteuid() or stat.S_IMODE(directory_stat.st_mode) & 0o077:
            fail()
        fd = os.open(f"{run_id}.json", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) & 0o077
                or info.st_size > 65536
            ):
                fail()
            content = handle.read(65537)
        if len(content) > 65536:
            fail()
        manifest = DrillManifest.model_validate_json(content)
    except OSError:
        fail()
    except ValueError:
        fail("DEPENDENCY_NOT_READY", "本地演练清单无效", 409)
    finally:
        if directory_fd is not None:
            os.close(directory_fd)
    if manifest.run_id != run_id:
        fail()
    return manifest


def install_local_routes(app, *, service, manifest_loader):
    """仅私有本地runner显式安装，生产install_farm_routes不引用此函数。"""
    router = APIRouter()

    @router.get("/api/iot/farm/v1/organizations/{organization_id}/alert-drills/{run_id}")
    def read_drill(request: Request, organization_id: UUID, run_id: UUID):
        if not service.local_test_mode or not request.client or request.client.host not in LOOPBACK:
            fail()
        manifest = _validated(DrillManifest, manifest_loader(run_id))
        if manifest.organization_id != organization_id or manifest.run_id != run_id:
            fail()
        actor = service.context(request, organization_id)
        value = service.run(actor, organization_id, lambda tx: read(tx, manifest))
        return JSONResponse({"data": serializable(value)}, headers={"Cache-Control": "private, no-store"})

    app.include_router(router)
