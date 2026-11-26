"""公司规则的草稿、不可变版本、明确生效和隔离试算；复用既有事实及事件链。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from heapq import heappop, heappush
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field, model_validator

from huahai_iot.metric_catalog import current_snapshot

from . import alert_presentation, koi_manual, nutrient_risk, pond_alerts, species_alerts
from . import models as m
from .repository import digest, fail, serializable

RULE_READ = "iot.alert_rules.read"
RULE_EDIT = "iot.alert_rules.edit"
RULE_ACTIVATE = "iot.alert_rules.activate"
NEW_PERMISSIONS = frozenset(
    {
        RULE_READ,
        RULE_EDIT,
        RULE_ACTIVATE,
        "iot.alert_simulations.read",
        "iot.alert_simulations.run",
        "iot.alert_baselines.read",
        "iot.alert_baselines.edit",
        "iot.alert_baselines.confirm",
    }
)
CAPABILITIES = {
    "imports": True,
    "baseline_confirmation": True,
    "weather_observed": True,
    "weather_forecast": True,
    "forecast_horizon_hours": [24],
}
MAX_SIMULATION_EVALUATIONS = 20000
MAX_SIMULATION_SEGMENTS = 2000


class RuleCheck(m.Input):
    definition: dict


class RuleSave(m.Command):
    expected_version: int = Field(strict=True, ge=0)
    definition: dict
    reason: str = Field(min_length=1, max_length=2000)


class RuleAction(m.Command):
    expected_version: int = Field(strict=True, ge=1)
    reason: str = Field(min_length=1, max_length=2000)


class SimulationCreate(m.Command):
    definition: dict
    unit_ids: list[UUID] = Field(min_length=1, max_length=20)
    start_at: datetime
    end_at: datetime
    mode: str
    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def valid(self):
        if self.mode != "CURRENT_HYPOTHESIS":
            raise ValueError("本期仅支持当前规则假设回放")
        if self.start_at.tzinfo is None or self.end_at.tzinfo is None:
            raise ValueError("试算时间必须含时区")
        if not timedelta(0) < self.end_at - self.start_at <= timedelta(days=7):
            raise ValueError("试算时间范围必须大于0且不超过7天")
        if self.end_at > datetime.now(UTC):
            raise ValueError("历史试算结束时间不能晚于当前时间")
        if len(set(self.unit_ids)) != len(self.unit_ids):
            raise ValueError("试算塘口不能重复")
        return self


class BaselineCreate(m.Command):
    expected_version: int = Field(default=0, strict=True, ge=0)
    unit_id: UUID
    metric_code: int = Field(strict=True)
    point_id: UUID | None = None
    value: m.ReferenceNumber
    unit: str = Field(min_length=1, max_length=50)
    provenance: str = Field(min_length=1, max_length=4000)
    valid_from: datetime
    valid_until: datetime
    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def valid(self):
        if self.valid_from.tzinfo is None or self.valid_until.tzinfo is None:
            raise ValueError("基线有效时间必须含时区")
        if self.valid_until <= self.valid_from:
            raise ValueError("基线有效截止必须晚于起点")
        return self


def permissions(tx):
    permitted = tx.permissions()
    owner = tx.is_company_permission_owner()
    return {
        "can_read": owner or RULE_READ in permitted,
        "can_edit": owner or RULE_EDIT in permitted,
        "can_activate": owner or RULE_ACTIVATE in permitted,
        "can_simulate": owner or "iot.alert_simulations.run" in permitted,
        "can_read_simulations": owner or "iot.alert_simulations.read" in permitted,
        "can_read_baselines": owner or "iot.alert_baselines.read" in permitted,
        "can_edit_baselines": owner or "iot.alert_baselines.edit" in permitted,
        "can_confirm_baselines": owner or "iot.alert_baselines.confirm" in permitted,
    }


def require(tx, code):
    if not tx.is_company_permission_owner():
        tx.require(code)


def _lock(tx):
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"alert-rule-center:{tx.org}",))


def _units(tx, *, unit_id=None, station_id=None):
    if unit_id:
        tx.resource("unit", unit_id)
    scope, params = tx.scope_sql("unit", "u")
    return tx.all(
        "SELECT u.*,s.name AS base_name,s.status AS station_status FROM farm.production_units u "
        "JOIN iot.stations s USING(organization_id,station_id) "
        f"WHERE u.organization_id=%s AND ({scope}) AND u.unit_type='POND' "
        "AND (%s::uuid IS NULL OR u.unit_id=%s) AND (%s::uuid IS NULL OR u.station_id=%s) "
        "ORDER BY u.station_id,u.code,u.unit_id",
        [tx.org, *params, unit_id, unit_id, station_id, station_id],
    )


def _scope_definition(tx, definition):
    for unit_id in definition["unit_ids"]:
        unit = tx.resource("unit", UUID(str(unit_id)))
        if unit["unit_type"] != "POND":
            fail("VALIDATION_FAILED", "预警方案仅适用塘口", 422)
    options = {str(row["species_id"]) for row in species_alerts.options(tx)}
    if any(str(value) not in options for value in definition.get("species_ids", [])):
        fail("VALIDATION_FAILED", "请选择本公司可用物种", 422)
    _, standards = species_alerts._catalog(tx)
    if any(
        str(value) not in {str(row["standard_id"]) for row in standards}
        for value in definition.get("standard_ids", [])
    ):
        fail("VALIDATION_FAILED", "请选择本公司已核对阶段标准", 422)


def normalized(tx, value, rule_id=None):
    from .rule_engine import validate_definition

    try:
        definition = validate_definition(
            value,
            metric_codes={
                r["code"] for r in koi_manual.company_metric_options(tx, pond_alerts.metric_options())
            },
        )
    except (ValueError, TypeError) as exc:
        fail("VALIDATION_FAILED", str(exc), 422)
    if rule_id:
        if definition.get("rule_id") and str(definition["rule_id"]) != str(rule_id):
            fail("VALIDATION_FAILED", "路径与规则编号不一致", 422)
        definition["rule_id"] = str(rule_id)
    for leaf in leaves(definition["condition"]):
        binding = current_snapshot().get(leaf["metric_code"])
        if binding is None or leaf["source"] not in binding.rule_sources:
            fail("VALIDATION_FAILED", "所选指标不支持该数据来源", 422)
    _scope_definition(tx, definition)
    return definition


def draft(tx, value, rule_id):
    from .rule_engine import validate_draft_shape

    try:
        validate_draft_shape(value)
    except (ValueError, TypeError, RecursionError) as exc:
        fail("VALIDATION_FAILED", str(exc), 422)
    # 草稿只要求可识别且有权的名称与适用塘；未完成条件留给check定位，不可执行。
    allowed = {
        "rule_id",
        "title",
        "condition",
        "severity",
        "sustain_seconds",
        "recovery_seconds",
        "stale_after_seconds",
        "unit_ids",
        "species_ids",
        "standard_ids",
        "time_window",
        "risk_profile",
        "risk_basis",
    }
    if not isinstance(value, dict) or set(value) - allowed or len(json.dumps(value)) > 65536:
        fail("VALIDATION_FAILED", "草稿字段或大小不符合契约", 422)
    if not isinstance(value.get("title"), str) or not 1 <= len(value["title"].strip()) <= 200:
        fail("VALIDATION_FAILED", "请填写规则名称", 422)
    ids = value.get("unit_ids")
    try:
        if not isinstance(ids, list) or not 1 <= len(ids) <= 500:
            raise ValueError()
        ids = [str(UUID(str(item))) for item in ids]
        if len(set(ids)) != len(ids):
            raise ValueError()
        if value.get("rule_id") and str(UUID(str(value["rule_id"]))) != str(rule_id):
            raise ValueError()
    except (ValueError, TypeError):
        fail("VALIDATION_FAILED", "规则适用塘或编号无效", 422)
    result = {**value, "title": value["title"].strip(), "unit_ids": ids, "rule_id": str(rule_id)}
    for key in ("species_ids", "standard_ids"):
        try:
            result[key] = [str(UUID(str(item))) for item in result.get(key, [])]
        except (ValueError, TypeError):
            fail("VALIDATION_FAILED", "物种或标准编号无效", 422)
    _scope_definition(tx, result)
    return result


def _read_rule_permission(tx):
    if not tx.is_company_permission_owner() and not tx.permissions() & {RULE_READ, RULE_EDIT, RULE_ACTIVATE}:
        tx.require(RULE_READ)


def leaves(condition):
    if condition["op"] == "compare":
        return [condition]
    return [leaf for child in condition["conditions"] for leaf in leaves(child)]


def matching_entries(entries, definition):
    return [
        entry
        for entry in entries
        if entry.get("active", True)
        and (not definition.get("species_ids") or str(entry.get("species_id")) in definition["species_ids"])
        and (
            not definition.get("standard_ids") or str(entry.get("standard_id")) in definition["standard_ids"]
        )
        and (not definition.get("standard_ids") or not entry.get("source_issue"))
    ]


def dependencies(definition):
    options = {row["code"]: row for row in pond_alerts.metric_options()}
    if not isinstance(definition.get("condition"), dict):
        return []
    try:
        selected = leaves(definition["condition"])
    except (KeyError, TypeError):
        return []
    return [
        {
            "source": row.get("source"),
            "metric_code": row["metric_code"],
            "metric_label": options[row["metric_code"]]["label"],
            "unit": options[row["metric_code"]]["unit"],
            "statistic": row["statistic"],
        }
        for row in selected
        if row.get("metric_code") in options and row.get("statistic")
    ]


def _visible(tx, row):
    # 多塘配置整体授权，不能通过一个塘的权限读到其他塘或草稿的适用范围。
    for definition in (row.get("draft_definition"), row.get("active_definition")):
        if definition:
            for unit_id in definition["unit_ids"]:
                tx.resource("unit", unit_id)
    return row


def _get(tx, rule_id, lock=False):
    row = tx.one(
        "SELECT * FROM farm.company_alert_rules WHERE organization_id=%s AND rule_id=%s"
        + (" FOR UPDATE" if lock else ""),
        (tx.org, rule_id),
    )
    if not row:
        fail()
    return _visible(tx, row)


def _public(tx, row):
    return {
        key: row.get(key)
        for key in (
            "rule_id",
            "title",
            "version",
            "status",
            "draft_definition",
            "active_definition",
            "active_version",
            "effective_at",
            "updated_at",
            "draft_metric_bindings",
            "active_metric_bindings",
        )
    } | {"permissions": {k: permissions(tx)[k] for k in ("can_edit", "can_activate")}}


def _list(tx, *, execution_view=False):
    visible = {str(row["unit_id"]) for row in _units(tx)}
    rows = tx.all(
        "SELECT * FROM farm.company_alert_rules WHERE organization_id=%s ORDER BY updated_at DESC,rule_id",
        (tx.org,),
    )
    if execution_view:
        selected = []
        for row in rows:
            active = row.get("active_definition")
            if not active or not (set(map(str, active["unit_ids"])) & visible):
                continue
            targets = [value for value in active["unit_ids"] if str(value) in visible]
            selected.append(
                {
                    **row,
                    "title": active["title"],
                    "active_definition": {**active, "unit_ids": targets},
                    "draft_definition": {**active, "unit_ids": targets},
                }
            )
        return selected
    return [
        row
        for row in rows
        if all(
            set(map(str, definition["unit_ids"])) <= visible
            for definition in (row.get("draft_definition"), row.get("active_definition"))
            if definition
        )
    ]


def catalog(tx):
    _read_rule_permission(tx)
    return {
        "items": [_public(tx, row) for row in _list(tx)],
        "metric_options": koi_manual.company_metric_options(tx, pond_alerts.metric_options()),
        "unit_options": [
            {k: row[k] for k in ("unit_id", "station_id", "code", "name", "base_name")} for row in _units(tx)
        ],
        "permissions": permissions(tx),
        "capabilities": CAPABILITIES,
        "risk_templates": nutrient_risk.templates(),
    }


def read(tx, rule_id):
    _read_rule_permission(tx)
    return _public(tx, _get(tx, rule_id))


def versions(tx, rule_id):
    _read_rule_permission(tx)
    _get(tx, rule_id)
    rows = tx.all(
        "SELECT version,status,definition,metric_bindings,active_version,effective_at,"
        "changed_at,reason,revision_id "
        "FROM farm.company_alert_rule_versions WHERE organization_id=%s AND rule_id=%s ORDER BY version DESC",
        (tx.org, rule_id),
    )
    # 历史版本也可能曾引用现在无权查看的塘。
    for row in rows:
        for unit_id in row["definition"]["unit_ids"]:
            tx.resource("unit", unit_id)
    return {"items": rows}


def _dependency_issues(tx, definition):
    from .alert_weather import sources
    from .repository import FarmError

    issues = []
    for leaf in leaves(definition["condition"]):
        binding = current_snapshot().get(leaf["metric_code"])
        if (
            current_snapshot().get_metric(leaf["metric_code"]) is None
            or binding is None
            or leaf["source"] not in binding.rule_sources
        ):
            issues.append(
                {"reason_code": "METRIC_NOT_EXECUTABLE", "message": "指标未登记、已停用或缺少可执行适配"}
            )
            continue
        if leaf["statistic"] == "DEVIATION_PERCENT":
            try:
                _baseline_for_rule(tx, leaf, definition)
            except FarmError as exc:
                if exc.code != "DEPENDENCY_NOT_READY":
                    raise
                issues.append({"reason_code": exc.code, "message": exc.message})
        if leaf["source"] == "WATER":
            continue
        if leaf["source"] == "WEATHER_FORECAST" and (
            leaf["metric_code"] != 41101 or leaf.get("forecast_hours") != 24
        ):
            issues.append(
                {"reason_code": "FORECAST_PARAMETER_UNAVAILABLE", "message": "当前预报只支持24小时空气温度"}
            )
            continue
        for unit_id in definition["unit_ids"]:
            source = sources(tx, tx.resource("unit", unit_id)["station_id"])
            if leaf["source"] == "WEATHER_FORECAST":
                if source["forecast"]["state"] != "CONFIGURED":
                    issues.append(
                        {
                            "reason_code": "FORECAST_SOURCE_NOT_CONFIGURED",
                            "message": "请先明确绑定该塘基地的天气来源",
                        }
                    )
            else:
                ids = set(map(str, source["observed"]["point_ids"]))
                codes = {
                    code
                    for point in source["point_options"]
                    if str(point["point_id"]) in ids
                    for code in point["metric_codes"]
                }
                if (
                    source["observed"]["state"] != "CONFIGURED"
                    or leaf["metric_code"] not in codes
                    or (leaf.get("point_id") and leaf["point_id"] not in ids)
                ):
                    issues.append(
                        {
                            "reason_code": "WEATHER_OBSERVED_NOT_CONFIGURED",
                            "message": "基地选定气象测点尚未提供该指标",
                        }
                    )
    return list({(item["reason_code"], item["message"]): item for item in issues}.values())


def check(tx, rule_id, body):
    if not tx.is_company_permission_owner() and not tx.permissions() & {RULE_EDIT, RULE_ACTIVATE}:
        tx.require(RULE_EDIT)
    definition = normalized(tx, body.definition, rule_id)
    issues = _dependency_issues(tx, definition)
    return {
        "valid": True,
        "definition": definition,
        "dependencies": dependencies(definition),
        "issues": issues,
        "impact": {"unit_count": len(definition["unit_ids"]), "unit_ids": definition["unit_ids"]},
        "can_activate": permissions(tx)["can_activate"] and not issues,
    }


def _audit(tx, kind, before, body, *, action=False):
    # 仅三类新配置按已授权动作跨作者修改，服务端固定免复核；普通业务审计不走此入口。
    edit_permissions = {
        "COMPANY_ALERT_RULE": RULE_EDIT,
        "ALERT_BASELINE": "iot.alert_baselines.edit",
        "ALERT_WEATHER_SOURCE": "iot.weather.configure",
    }
    action_permissions = {
        "COMPANY_ALERT_RULE": RULE_ACTIVATE,
        "ALERT_BASELINE": "iot.alert_baselines.confirm",
    }
    require(tx, (action_permissions if action else edit_permissions)[kind])
    old = (
        tx.one(
            "SELECT * FROM farm.business_records WHERE organization_id=%s AND record_id=%s FOR UPDATE",
            (tx.org, before["record_id"]),
        )
        if before and before.get("record_id")
        else None
    )
    if before and (not old or old["record_kind"] != kind):
        fail("DEPENDENCY_NOT_READY", "配置审计记录不完整，请重新读取", 409)
    record_id, revision = tx.new_revision(
        kind,
        datetime.now(UTC),
        body.model_dump(mode="json"),
        old=old,
        record_id=old["record_id"] if old else None,
        operation="CORRECT" if old else "CREATE",
        reason=body.reason,
        no_review=True,
    )
    return record_id, revision, tx.finish(record_id, revision)


def _action_audit(tx, kind, before, body):
    return _audit(tx, kind, before, body, action=True)


def metric_bindings(definition):
    try:
        selected = leaves(definition.get("condition", {}))
    except (KeyError, TypeError):
        return []
    codes = sorted({leaf.get("metric_code") for leaf in selected if type(leaf.get("metric_code")) is int})
    return [binding.freeze() for code in codes if (binding := current_snapshot().get(code))]


def rule_sources(tx, rule_id, version):
    _read_rule_permission(tx)
    _get(tx, rule_id)
    if not tx.is_company_permission_owner() and not tx.permissions() & {
        "iot.alert_imports.read",
        "iot.alert_imports.edit",
    }:
        tx.require("iot.alert_imports.read")
    history = tx.one(
        "SELECT version,definition FROM farm.company_alert_rule_versions "
        "WHERE organization_id=%s AND rule_id=%s AND version=%s",
        (tx.org, rule_id, version),
    )
    if not history:
        fail()
    for unit_id in history["definition"].get("unit_ids", []):
        tx.resource("unit", unit_id)
    selected = tx.all(
        "SELECT source_refs,rule_definition_hash,derived_from_rule_version "
        "FROM farm.alert_rule_source_references WHERE organization_id=%s AND rule_id=%s AND rule_version=%s",
        (tx.org, rule_id, version),
    )
    return {
        "items": [
            {**row, "definition_differs": row["rule_definition_hash"] != digest(history["definition"])}
            for row in selected
        ]
    }


def _history(tx, row, body, revision):
    active = row["status"] == "ENABLED" and row["active_version"] == row["version"]
    definition = row["active_definition"] if active else row["draft_definition"]
    bindings = row.get("active_metric_bindings" if active else "draft_metric_bindings")
    tx.insert(
        "company_alert_rule_versions",
        {
            "organization_id": tx.org,
            "rule_id": row["rule_id"],
            "version": row["version"],
            "status": row["status"],
            "definition": Jsonb(definition),
            "metric_bindings": Jsonb(bindings if bindings is not None else metric_bindings(definition)),
            "active_version": row["active_version"],
            "effective_at": row["effective_at"],
            "revision_id": revision["revision_id"],
            "changed_by": tx.actor,
            "reason": body.reason,
        },
    )
    # 导入来源随规则版本继承，原文和最初草稿摘要始终保持不变。
    previous_sources = tx.all(
        "SELECT * FROM farm.alert_rule_source_references WHERE organization_id=%s AND rule_id=%s "
        "AND rule_version=(SELECT max(rule_version) FROM farm.alert_rule_source_references "
        "WHERE organization_id=%s AND rule_id=%s AND rule_version<%s)",
        (tx.org, row["rule_id"], tx.org, row["rule_id"], row["version"]),
    )
    for source in previous_sources:
        tx.insert(
            "alert_rule_source_references",
            {
                "organization_id": tx.org,
                "rule_id": row["rule_id"],
                "rule_version": row["version"],
                "candidate_id": source["candidate_id"],
                "candidate_version": source["candidate_version"],
                "source_refs": Jsonb(source["source_refs"]),
                "rule_definition_hash": source["rule_definition_hash"],
                "derived_from_rule_version": source["derived_from_rule_version"],
            },
        )


def _save_draft_version(tx, body, definition, selected_id, *, update):
    _lock(tx)
    before = _get(tx, selected_id, True) if update else None
    if (before["version"] if before else 0) != body.expected_version:
        fail("VERSION_CONFLICT", "规则已有新版本，请保留草稿并重新读取", 409)
    record_id, revision, receipt = _audit(tx, "COMPANY_ALERT_RULE", before, body)
    version = body.expected_version + 1
    row = tx.one(
        "INSERT INTO farm.company_alert_rules(organization_id,rule_id,title,version,status,"
        "draft_definition,record_id,updated_by) VALUES(%s,%s,%s,%s,'DRAFT',%s,%s,%s) "
        "ON CONFLICT(organization_id,rule_id) DO UPDATE SET "
        "title=excluded.title,version=excluded.version,"
        "draft_definition=excluded.draft_definition,updated_by=excluded.updated_by,"
        "updated_at=now() RETURNING *",
        (tx.org, selected_id, definition["title"], version, Jsonb(definition), record_id, tx.actor),
    )
    row["draft_metric_bindings"] = metric_bindings(definition)
    tx.execute(
        "UPDATE farm.company_alert_rules SET draft_metric_bindings=%s "
        "WHERE organization_id=%s AND rule_id=%s AND version=%s",
        (Jsonb(row["draft_metric_bindings"]), tx.org, selected_id, version),
    )
    _history(tx, row, body, revision)
    return {**_public(tx, row), **receipt}


def save_import_draft(tx, definition, reason, *, client_command_id):
    """由导入命令在同一事务内调用，不创建第二份幂等回执。"""
    require(tx, RULE_EDIT)
    selected_id = uuid4()
    body = RuleSave(
        client_command_id=client_command_id, expected_version=0, definition=definition, reason=reason
    )
    return _save_draft_version(tx, body, draft(tx, definition, selected_id), selected_id, update=False)


def save(tx, body, rule_id=None):
    require(tx, RULE_EDIT)
    selected_id = rule_id or uuid4()
    definition = draft(tx, body.definition, selected_id)

    return tx.command(
        f"alert-rule-save:{selected_id}" if rule_id else "alert-rule-create",
        body,
        lambda: _save_draft_version(tx, body, definition, selected_id, update=rule_id is not None),
    )


def action(tx, rule_id, body, *, enabled):
    require(tx, RULE_ACTIVATE)
    # 权限与资源校验在重放命令前执行。
    _get(tx, rule_id)

    def apply():
        _lock(tx)
        before = _get(tx, rule_id, True)
        if before["version"] != body.expected_version:
            fail("VERSION_CONFLICT", "规则已有新版本，请重新读取", 409)
        definition = (
            normalized(tx, before["draft_definition"], rule_id)
            if enabled
            else before.get("active_definition") or before["draft_definition"]
        )
        if enabled:
            issues = _dependency_issues(tx, definition)
            if issues:
                fail("DEPENDENCY_NOT_READY", "；".join(item["message"] for item in issues), 409)
        record_id, revision, receipt = _action_audit(tx, "COMPANY_ALERT_RULE", before, body)
        now = datetime.now(UTC)
        version = before["version"] + 1
        row = tx.one(
            "UPDATE farm.company_alert_rules SET version=%s,status=%s,active_definition=%s,"
            "active_version=%s,effective_at=%s,updated_at=%s,updated_by=%s WHERE organization_id=%s "
            "AND rule_id=%s AND version=%s RETURNING *",
            (
                version,
                "ENABLED" if enabled else "DISABLED",
                Jsonb(definition) if enabled else None,
                version if enabled else None,
                now if enabled else None,
                now,
                tx.actor,
                tx.org,
                rule_id,
                before["version"],
            ),
        )
        if not row:
            fail("VERSION_CONFLICT", "规则已有新版本", 409)
        row["active_metric_bindings"] = metric_bindings(definition) if enabled else None
        tx.execute(
            "UPDATE farm.company_alert_rules SET active_metric_bindings=%s "
            "WHERE organization_id=%s AND rule_id=%s AND version=%s",
            (Jsonb(row["active_metric_bindings"]) if enabled else None, tx.org, rule_id, version),
        )
        _history(tx, row, body, revision)
        # 停用/改版不伪造恢复；旧风险保留为退役历史。
        tx.execute(
            "UPDATE farm.pond_alert_events SET status='RETIRED',updated_at=%s,revision=revision+1 "
            "WHERE organization_id=%s AND rule_id=%s AND status='ACTIVE' AND alert_type "
            "IN('RULE','FORECAST')",
            (now, tx.org, rule_id),
        )
        return {**_public(tx, row), **receipt}

    return tx.command(f"alert-rule-{'activate' if enabled else 'disable'}:{rule_id}", body, apply)


def observation_selectors(leaves, source):
    selected = set()
    for leaf in leaves:
        if leaf["source"] != source:
            continue
        selected.add((leaf["metric_code"], leaf.get("point_id", ""), leaf.get("channel_id", "")))
        if leaf["statistic"] == "SPATIAL_DIFFERENCE":
            selected.add((leaf["metric_code"], leaf["reference_point_id"], leaf.get("reference_channel_id", "")))
    return tuple(sorted(selected))


def observations(tx, unit_id, start_at, end_at):
    from .point_profiles import project_inputs

    tx.require("iot.telemetry.read")
    tx.resource("unit", unit_id)
    result = tx.one(
        "SELECT farm.alert_rule_observations(%s,%s,%s,%s) AS observations", (unit_id, start_at, end_at, 2000)
    )["observations"]
    rows = [{**row, "source": "WATER", "value": row.get("value_text")} for row in result["items"]]
    return project_inputs(tx, unit_id, rows), result.get("has_more", False)


def live_observation_pages(read, unit_id, metric_codes, selectors=()):
    from .rule_engine import MAX_OBSERVATIONS

    cursor = (None, None)
    rows, seen = [], set()
    version = None
    while True:
        size = min(2000, MAX_OBSERVATIONS + 1 - len(rows))
        page = read(size, *cursor)
        if (
            not isinstance(page, dict)
            or not isinstance(page.get("items"), list)
            or type(page.get("has_more")) is not bool
            or len(page["items"]) > size
            or (page["has_more"] and len(page["items"]) != size)
            or (cursor[0] is not None and page.get("source_version") != version)
        ):
            fail("DEPENDENCY_NOT_READY", "预警采样分页依据不完整", 503)
        version = page.get("source_version")
        for item in page["items"]:
            try:
                key = (pond_alerts.instant(item["stored_at"]), UUID(str(item["event_id"])))
                if (
                    key[0] is None or key[1] in seen or (cursor[0] is not None and key <= cursor)
                    or str(item["unit_id"]) != str(unit_id)
                    or type(item["metric_code"]) is not int or item["metric_code"] not in metric_codes
                    or selectors and not any(
                        item["metric_code"] == code
                        and (not point or str(item.get("point_id")) == point)
                        and (not channel or item.get("channel_id") == channel)
                        for code, point, channel in selectors
                    )
                ):
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                fail("DEPENDENCY_NOT_READY", "预警采样分页顺序或归属异常", 503)
            rows.append(item)
            seen.add(key[1])
            cursor = key
        if len(rows) > MAX_OBSERVATIONS or (len(rows) == MAX_OBSERVATIONS and page["has_more"]):
            return [], True, version
        if not page["has_more"]:
            return rows, False, version


def live_observations(tx, unit_id, start_at, end_at, metric_codes, selectors=()):
    from .point_profiles import project_inputs

    tx.require("iot.telemetry.read")
    tx.resource("unit", unit_id)

    def read(size, stored_at, event_id):
        row = tx.one(
            "SELECT farm.alert_water_live_page(%s,%s,%s,%s,%s,%s,%s,%s::jsonb) AS observations",
            (unit_id, start_at, end_at, size, list(metric_codes), stored_at, event_id, Jsonb(selectors) if selectors else None),
        )
        return row.get("observations") if isinstance(row, dict) else None

    items, truncated, _version = live_observation_pages(read, unit_id, metric_codes, selectors)
    rows = [{**row, "source": "WATER", "value": row.get("value_text")} for row in items]
    return project_inputs(tx, unit_id, rows) if rows else [], truncated


def supporting_results(result):
    if result.get("truth") != "TRUE":
        return []
    if "supporting_paths" in result:
        paths = result["supporting_paths"]
        if not isinstance(paths, list) or not paths:
            fail("DEPENDENCY_NOT_READY", "成立条件缺少可核对的判断证明路径", 503)
        leaves = []
        for path in paths:
            node = result
            if not isinstance(path, list):
                fail("DEPENDENCY_NOT_READY", "判断证明路径不符合合同", 503)
            for index in path:
                children = node.get("children")
                if type(index) is not int or not isinstance(children, list) or not 0 <= index < len(children):
                    fail("DEPENDENCY_NOT_READY", "判断证明路径无法对应原条件", 503)
                node = children[index]
                if not isinstance(node, dict) or node.get("truth") != "TRUE":
                    fail("DEPENDENCY_NOT_READY", "判断证明路径引用了未成立的条件", 503)
            if node.get("condition", {}).get("op") != "compare" or node.get("truth") != "TRUE":
                fail("DEPENDENCY_NOT_READY", "判断证明路径未对应成立的比较条件", 503)
            leaves.append(node)
        return leaves
    condition = result.get("condition", {})
    if condition.get("op") == "compare":
        return [result]
    children = [
        supporting_results(child) for child in result.get("children", []) if child.get("truth") == "TRUE"
    ]
    if condition.get("op") == "any":
        # 任一实测分支已独立成立时，用它证明当前异常，预报不改写为未来风险。
        return min(
            children,
            key=lambda rows: any(
                row.get("condition", {}).get("source") == "WEATHER_FORECAST" for row in rows
            ),
            default=[],
        )
    return [row for child in children for row in child]


def _result(
    definition,
    rows,
    *,
    now,
    unit_id,
    truncated=False,
    test_only=False,
    baselines=None,
    unavailable_sources=None,
):
    from .rule_engine import evaluate_condition, in_time_window

    if not in_time_window(definition.get("time_window"), now):
        return {
            "truth": "UNKNOWN",
            "missing": ["当前不在规则适用时段"],
            "evidence": [],
            "observed_at": None,
            "input_fingerprint": None,
        }
    unavailable_codes = {
        leaf["metric_code"]
        for leaf in leaves(definition["condition"])
        if current_snapshot().get_metric(leaf["metric_code"]) is None
    }
    unavailable = set(unavailable_sources or ()) | ({"WATER"} if truncated else set())

    available_rows = [
        row
        for row in rows
        if row.get("input_source", row.get("source", "WATER")) not in unavailable
        and pond_alerts.metric_reference_valid(row)
    ]
    result = evaluate_condition(
        definition["condition"],
        available_rows,
        now=now,
        unit_id=unit_id,
        stale_after_seconds=definition["stale_after_seconds"],
        baselines=baselines or {},
        test_only=test_only,
    )
    if unavailable_codes:
        result.setdefault("missing", []).append("部分指标未登记、已停用或暂不可执行")
    if len(available_rows) < len(rows) and not unavailable:
        result.setdefault("missing", []).append("部分采样的指标版本或语义待核对")
    if unavailable:
        result.setdefault("missing", []).append("部分来源样本超过上限，未使用不完整窗口")
    result = nutrient_risk.complete_result(definition, result)
    if "supporting_input_indices" in result:
        indices = result["supporting_input_indices"]
        if not isinstance(indices, list) or (result.get("truth") in {"TRUE", "FALSE"} and not indices):
            fail("DEPENDENCY_NOT_READY", "判断证明缺少可核对的输入索引", 503)
        if any(type(index) is not int or not 0 <= index < len(available_rows) for index in indices):
            fail("DEPENDENCY_NOT_READY", "判断证明输入索引超出实际输入范围", 503)
        if result.get("truth") == "TRUE" and "supporting_paths" in result:
            supporting_results(result)
        selected_rows = [available_rows[index] for index in indices]
    else:
        used = set()
        for leaf in supporting_results(result):
            if isinstance(leaf.get("values"), list):
                inputs = [
                    item
                    for value in leaf["values"]
                    if value.get("truth") == "TRUE"
                    for item in value.get("inputs", [])
                ]
            else:
                inputs = leaf.get("evidence", [])
            used.update(str(item["event_id"]) for item in inputs if item.get("event_id") is not None)
        selected_rows = [row for row in available_rows if str(row.get("event_id")) in used]
    versions = {}
    received = [pond_alerts.instant(row.get("received_at")) for row in selected_rows]
    result["input_received_at"] = max(received).isoformat() if received and all(received) else None
    result["historical_inputs"] = any(
        row.get("historical_attribution") and row.get("source_current_at_query") is not True
        for row in selected_rows
    )
    for row in selected_rows:
        if row.get("source_version") is None:
            continue
        value = {
            key: row[key]
            for key in ("forecast_batch_id", "source_version", "expires_at", "station_id", "point_id")
            if key in row
        }
        value["input_source"] = row.get("input_source", row.get("source"))
        key = (
            value["input_source"],
            str(value["source_version"]),
            str(value.get("forecast_batch_id")),
            str(value.get("point_id")),
        )
        versions[key] = value
    result["metric_bindings"] = metric_bindings(definition)
    result["source_versions"] = list(versions.values())
    return result


def _simulation_context_start(definition, start_at, source=None):
    start_at = pond_alerts.instant(start_at)
    first = start_at
    for leaf in leaves(definition["condition"]):
        if leaf["source"] == "WEATHER_FORECAST" or source and leaf["source"] != source:
            continue
        duration = max(definition["stale_after_seconds"], leaf.get("window_seconds", 0))
        first = min(first, start_at - timedelta(seconds=duration))
        if leaf["statistic"] == "DAY_RANGE":
            first = min(
                first,
                start_at.astimezone(ZoneInfo(leaf["timezone"]))
                .replace(hour=0, minute=0, second=0, microsecond=0)
                .astimezone(UTC),
            )
    return first


def _simulation_inputs(read, start_at, end_at, *, limit=2000):
    """最多两段窄读取；区间端点重复不当成新事实。"""
    rows, seen = [], set()
    first, end_at = pond_alerts.instant(start_at), pond_alerts.instant(end_at)
    for _ in range(2):
        last = min(first + timedelta(days=7), end_at)
        items, truncated = read(first, last)
        for row in items:
            key = json.dumps(serializable(row), sort_keys=True, separators=(",", ":"))
            if key not in seen:
                seen.add(key)
                rows.append(row)
                if len(rows) > limit:
                    return rows[:limit], True
        if truncated or last == end_at:
            return rows, truncated
        first = last
    fail("VALIDATION_FAILED", "试算上下文读取超过支持范围，请缩短时间范围", 422)


def _input_entry_time(row):
    source = row.get("input_source", row.get("source", "WATER"))
    return pond_alerts.instant(
        row.get("issued_at") if source == "WEATHER_FORECAST" else row.get("observed_at")
    )


def _schedule_input_edges(add, definitions, rows, start_at, end_at, baseline_rows, unavailable):
    """在线评价与历史试算共用事实、时段和有效期边界；不生成采样。"""
    from .rule_engine import instant

    epsilon = timedelta(microseconds=1)
    conditions = [leaf for selected in definitions for leaf in leaves(selected["condition"])]
    stale_seconds = {selected["stale_after_seconds"] for selected in definitions}
    for row in rows:
        source = row.get("input_source", row.get("source", "WATER"))
        if source in unavailable:
            continue
        at = _input_entry_time(row)
        if at is None:
            continue
        add(at)
        profile = row.get("point_profile")
        if isinstance(profile, dict):
            for field in ("valid_until", "position_valid_until"):
                if profile.get(field) is not None:
                    try:
                        profile_end = instant(profile[field])
                    except ValueError:
                        profile_end = None
                    add(profile_end)
        provenance = row.get("collection_provenance")
        if (
            isinstance(provenance, dict)
            and provenance.get("managed") is True
            and provenance.get("resolution_state") == "RESOLVED"
        ):
            add(pond_alerts.instant(provenance.get("effective_from")), edge=True)
            add(pond_alerts.instant(provenance.get("effective_until")), edge=True)
        for duration in stale_seconds:
            if timedelta(seconds=duration) <= end_at - at:
                add(at + timedelta(seconds=duration), edge=True)
        for leaf in conditions:
            if source != leaf["source"] or row.get("metric_code") != leaf["metric_code"]:
                continue
            if source == "WEATHER_FORECAST":
                valid = pond_alerts.instant(row.get("valid_at"))
                add(pond_alerts.instant(row.get("expires_at")), edge=True)
                if valid:
                    add(valid, edge=True)
                    if valid - start_at >= timedelta(hours=leaf["forecast_hours"]):
                        add(valid - timedelta(hours=leaf["forecast_hours"]), edge=True)
            elif leaf.get("window_seconds"):
                if timedelta(seconds=leaf["window_seconds"]) <= end_at - at:
                    add(at + timedelta(seconds=leaf["window_seconds"]), edge=True)
    for baseline in baseline_rows:
        add(baseline.get("valid_from"), edge=True)
        add(baseline.get("valid_until"), edge=True)

    zones = {leaf["timezone"] for leaf in conditions if leaf["statistic"] == "DAY_RANGE"}
    schedules = [selected["time_window"] for selected in definitions if selected.get("time_window")]
    zones.update(schedule["timezone"] for schedule in schedules)
    for name in zones:
        zone = ZoneInfo(name)
        day = start_at.astimezone(zone).date()
        last_day = end_at.astimezone(zone).date()
        day = day - timedelta(days=1) if day > datetime.min.date() else day
        last_day = last_day + timedelta(days=1) if last_day < datetime.max.date() else last_day
        while day <= last_day:
            labels = {"00:00"}
            for schedule in schedules:
                if schedule["timezone"] == name:
                    labels.update((schedule["start"], schedule["end"]))
            for label in labels:
                local = datetime.fromisoformat(str(day) + "T" + label)
                for fold in (0, 1):
                    at = local.replace(tzinfo=zone, fold=fold).astimezone(UTC)
                    if at.astimezone(zone).replace(tzinfo=None) == local:
                        add(at, edge=True)
            if day == last_day:
                break
            day += timedelta(days=1)
        # 时区跳变也可能越过不存在的时段边界；只入堆跳变点，不按小时评价。
        previous = start_at
        while previous < end_at:
            last = previous + min(timedelta(hours=1), end_at - previous)
            offset = previous.astimezone(zone).utcoffset()
            if last.astimezone(zone).utcoffset() != offset:
                left, right = previous, last
                while right - left > epsilon:
                    middle = left + (right - left) // 2
                    if middle.astimezone(zone).utcoffset() == offset:
                        left = middle
                    else:
                        right = middle
                add(right, edge=True)
            previous = last



def _schedule_result_edges(add, state, result, definition, at, end_at, *, day_spans=None):
    from .rule_engine import instant

    epsilon = timedelta(microseconds=1)
    def day_coverage_edges(result, at):
        condition = result.get("condition", {})
        if condition.get("statistic") == "DAY_RANGE":
            midnight = (
                at.astimezone(ZoneInfo(condition["timezone"]))
                .replace(hour=0, minute=0, second=0, microsecond=0)
                .astimezone(UTC)
            )
            spans = day_spans
            if spans is None:
                spans = []
                for value in result.get("values", []):
                    times = [instant(item["observed_at"]) for item in value["inputs"]]
                    if times:
                        spans.append((min(times), max(times)))
            for first, last in spans:
                span = Decimal(str((last - first).total_seconds()))
                duration_us = int(span * 100000000 / Decimal(condition["minimum_coverage_percent"]))
                if duration_us < (end_at - midnight) // epsilon:
                    due = midnight + timedelta(microseconds=duration_us + 1)
                    if due > at:
                        add(due)
        for child in result.get("children", []):
            day_coverage_edges(child, at)


    if result.get("clock_mode") == "FORECAST_VALIDITY":
        if result["truth"] == "TRUE" and not state.get("active") and state.get("bad_since"):
            due = instant(state["bad_since"]) + timedelta(seconds=definition["sustain_seconds"])
            if due > at:
                add(due)
        elif result["truth"] == "FALSE" and state.get("active") and state.get("good_since"):
            due = instant(state["good_since"]) + timedelta(seconds=definition["recovery_seconds"])
            if due > at:
                add(due)
    day_coverage_edges(result, at)


def _simulation_replay(
    definition,
    rows,
    *,
    start_at,
    end_at,
    unit_id,
    truncated,
    baselines,
    unavailable_sources,
    budget,
    history_bundle=None,
    replay_start_at=None,
):
    """仅调度真实输入边界及可证明的墙钟到期，不生成实测样本。"""
    from .rule_engine import instant, transition

    display_start, end_at = instant(start_at), instant(end_at)
    start_at = instant(replay_start_at) if replay_start_at is not None else display_start
    if (
        not start_at <= display_start < end_at
        or end_at - start_at > timedelta(days=14)
        or replay_start_at is not None
        and history_bundle is None
    ):
        fail("VALIDATION_FAILED", "试算预热起点或历史依据不正确", 422)
    history = None
    if history_bundle is not None:
        from .alert_rule_replay import ReplayHistory

        history = ReplayHistory(history_bundle, unit_id)
    definitions = history.definitions(start_at, end_at) if history else [definition]
    epsilon = timedelta(microseconds=1)
    pending, scheduled = [], set()
    initial_count = budget["evaluations"]
    unavailable = set(unavailable_sources) | ({"WATER"} if truncated else set())

    def add(at, *, edge=False):
        if at is None:
            return
        at = instant(at)
        if not start_at <= at <= end_at:
            return
        for value in (at, at + epsilon) if edge and at < end_at else (at,):
            if value not in scheduled:
                if len(scheduled) >= MAX_SIMULATION_EVALUATIONS:
                    fail("VALIDATION_FAILED", "试算评价时点过多，请缩短时间或减少条件", 422)
                scheduled.add(value)
                heappush(pending, value)

    add(start_at)
    add(display_start)
    add(end_at)
    if history:
        for edge in history.edges():
            add(edge)
    _schedule_input_edges(
        add, definitions, rows, start_at, end_at,
        history.baseline_rows() if history else baselines.values(), unavailable,
    )

    state, segments = {}, []
    context_segments, context_key, current_signature = [], None, None
    late_baselines_used = {}
    proven_state, proof_since, initial_state = None, None, None
    final = {"truth": "UNKNOWN", "missing": ["NO_OBSERVATIONS"], "evidence": []}
    while pending:
        at = heappop(pending)
        budget["evaluations"] += 1
        if budget["evaluations"] > MAX_SIMULATION_EVALUATIONS:
            fail("VALIDATION_FAILED", "试算评价次数超过上限，请缩短时间或减少塘口", 422)
        subset = [row for row in rows if (observed := _input_entry_time(row)) is not None and observed <= at]
        context = history.context(at) if history else None
        selected = context.get("definition") if context else definition
        signature = context.get("version_signature") if context else None
        if history and signature != current_signature:
            state, proven_state, proof_since = {}, None, None
            current_signature = signature
        blocked = bool(
            context
            and (not selected or context["state"] == "DISABLED" or context.get("applicability") != "TRUE")
        )
        if blocked:
            final = {
                "truth": "UNKNOWN",
                "missing": context.get("missing") or [context.get("reason_code", "RULE_NOT_APPLICABLE")],
                "evidence": [],
                "observed_at": None,
                "input_fingerprint": None,
            }
            state, changes, proven_state, proof_since = {}, [], None, None
        else:
            from contextlib import nullcontext

            from huahai_iot.metric_catalog import catalog_scope

            archive, binding_issues = (
                history.metric_snapshot(context) if history and history.as_was else (None, [])
            )
            with catalog_scope(archive) if archive is not None else nullcontext():
                final = _result(
                    selected,
                    history.inputs(subset, context) if history else subset,
                    now=at,
                    unit_id=unit_id,
                    truncated=truncated,
                    baselines=history.baselines(context) if history else baselines,
                    unavailable_sources=unavailable_sources,
                )
            if binding_issues:
                final["metric_binding_issues"] = binding_issues
            effective = max(start_at, instant(context["effective_since"])) if context else start_at
            state, changes = transition(
                state,
                final,
                now=at,
                effective_at=effective,
                sustain_seconds=selected["sustain_seconds"],
                recovery_seconds=selected["recovery_seconds"],
                stale_after_seconds=selected["stale_after_seconds"],
            )
            if history:
                if final["truth"] == "UNKNOWN":
                    proven_state, proof_since = None, None
                else:
                    side = "bad_since" if final["truth"] == "TRUE" else "good_since"
                    duration = selected["sustain_seconds" if final["truth"] == "TRUE" else "recovery_seconds"]
                    clock = instant(final.get("clock_at", final["observed_at"]))
                    if (
                        state.get(side)
                        and max(0, (max(clock, effective) - instant(state[side])).total_seconds()) >= duration
                    ):
                        proof = "ACTIVE" if final["truth"] == "TRUE" else "INACTIVE"
                        if proven_state != proof:
                            proven_state, proof_since = proof, at
        if history:
            final["history_context"] = context
            evaluated_baselines = {
                (str(entry.get("baseline_id")), entry.get("baseline_version"))
                for entry in final.get("evidence", [])
                if entry.get("baseline_id") is not None
            }
            late = [
                dict(row)
                for row in context.get("late_confirmed_baselines", [])
                if (str(row["baseline_id"]), row["version"]) in evaluated_baselines
            ] if at >= display_start else []
            for row in late:
                late_baselines_used[(row["baseline_id"], row["version"], row["confirmed_at"])] = row
            if at == display_start:
                initial_state = {
                    "state": proven_state or "UNKNOWN",
                    "requires_input_proof": proven_state is None,
                    "started_before_interval": proven_state == "ACTIVE" and proof_since < display_start,
                    "proof_at": proof_since.isoformat() if proof_since else None,
                    "reason_code": None if proven_state else "INITIAL_STATE_UNPROVEN",
                }
            if at >= display_start:
                key = digest(
                    {
                        "signature": signature,
                        "state": context["state"],
                        "truth": final["truth"],
                        "applicability": context.get("applicability"),
                        "missing": context.get("missing"),
                        "late_confirmed_baselines": late,
                    }
                )
                if context_segments:
                    context_segments[-1]["end_at"] = at.isoformat()
                if key != context_key:
                    context_segments.append(
                        {
                            "start_at": at.isoformat(),
                            "end_at": at.isoformat(),
                            "state": context["state"],
                            "truth": final["truth"],
                            "applicability": context.get("applicability"),
                            "rule_version": context.get("rule_version"),
                            "version_signature": signature,
                            "missing": context.get("missing", []),
                            "result_missing": final.get("missing", [])[:64],
                            "late_confirmed_baselines": late,
                        }
                    )
                    context_key = key
                    budget["segments"] += 1
        budget["segments"] += len(changes)
        if budget["segments"] > MAX_SIMULATION_SEGMENTS:
            fail("VALIDATION_FAILED", "试算变化时段过多，请缩短时间或减少塘口", 422)
        if at >= display_start:
            segments.extend({"action": action, "at": at} for action in changes)
        _schedule_result_edges(add, state, final, selected, at, end_at)
    if history:
        final["context_segments"] = context_segments
        final["interval_initial_state"] = initial_state
        final["late_confirmed_baselines"] = list(late_baselines_used.values())
    return final, segments, budget["evaluations"] - initial_count


def create_simulation(tx, body):
    from .alert_simulations import create

    return create(tx, body)


def simulations(tx, simulation_id=None):
    require(tx, "iot.alert_simulations.read")
    visible = {str(row["unit_id"]) for row in _units(tx)}
    # 列表不搬运冻结输入；授权过滤必须在LIMIT之前，明细再按需读取。
    projection = ("*" if simulation_id else
                  "simulation_id,mode,status,start_at,end_at,created_at,unit_ids,"
                  "jsonb_build_object('title',definition->'title','unit_ids',definition->'unit_ids',"
                  "'rule_id',definition->'rule_id') AS definition")
    rows = tx.all(
        f"SELECT {projection} FROM farm.alert_simulations WHERE organization_id=%s "
        "AND (%s::uuid IS NULL OR simulation_id=%s) AND unit_ids <@ %s::uuid[] "
        "AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(definition->'unit_ids') ref "
        "WHERE NOT ref=ANY(%s::text[])) ORDER BY created_at DESC,simulation_id DESC LIMIT 101",
        (tx.org, simulation_id, simulation_id, sorted(visible), sorted(visible)),
    )
    rows = [
        row
        for row in rows
        if (set(map(str, row["unit_ids"])) | set(map(str, row["definition"].get("unit_ids", [])))) <= visible
    ]
    if simulation_id:
        if not rows:
            fail()
        return rows[0]
    return {"items": rows[:100], "has_more": len(rows) > 100}


def _read_baselines(tx):
    if not tx.is_company_permission_owner() and not tx.permissions() & {
        "iot.alert_baselines.read",
        "iot.alert_baselines.edit",
        "iot.alert_baselines.confirm",
    }:
        tx.require("iot.alert_baselines.read")


def baselines(tx):
    from .point_profiles import baseline_snapshot, baseline_status

    _read_baselines(tx)
    available_units = _units(tx)
    units = [row["unit_id"] for row in available_units]
    rows = tx.all(
        "SELECT * FROM farm.alert_baselines WHERE organization_id=%s "
        "AND unit_id=ANY(%s::uuid[]) ORDER BY created_at DESC LIMIT 200", (tx.org, units))
    positions = {}
    for row in rows:
        key = str(row["unit_id"])
        if row["status"] == "CONFIRMED" and key not in positions:
            positions[key] = baseline_snapshot(tx, row["unit_id"])
        row["position_status"] = baseline_status(row, positions.get(key, {}))
    return {
        "unit_options": [
            {k: row[k] for k in ("unit_id", "station_id", "code", "name", "base_name")}
            for row in available_units
        ],
        "items": rows,
        "permissions": permissions(tx),
        "metric_options": koi_manual.company_metric_options(tx, pond_alerts.metric_options()),
        "confirmation_state": "MANUAL_FIXED_VERSION",
    }


def create_baseline(tx, body, baseline_id=None):
    from .point_profiles import validate_baseline_point

    require(tx, "iot.alert_baselines.edit")
    unit = tx.resource("unit", body.unit_id)
    if baseline_id:
        _baseline(tx, baseline_id)
    if unit["unit_type"] != "POND":
        fail("VALIDATION_FAILED", "基线仅适用塘口", 422)
    company_options = koi_manual.company_metric_options(tx, pond_alerts.metric_options())
    options = {row["code"]: row for row in company_options}
    if body.metric_code not in options or options[body.metric_code]["unit"] != body.unit:
        fail("VALIDATION_FAILED", "基线指标或单位与指标目录不一致", 422)
    if body.point_id:
        validate_baseline_point(tx, body.unit_id, body.point_id, body.valid_from, body.valid_until)

    def apply():
        _lock(tx)
        before = _baseline(tx, baseline_id, lock=True) if baseline_id else None
        if (before["version"] if before else 0) != body.expected_version:
            fail("VERSION_CONFLICT", "基线已有新版本，请重新读取", 409)
        if before and (
            str(before["unit_id"]) != str(body.unit_id)
            or before["metric_code"] != body.metric_code
            or str(before.get("point_id")) != str(body.point_id)
        ):
            fail("VALIDATION_FAILED", "基线塘口、指标和测点不可更换，请另建基线", 422)
        record_id, revision, receipt = _audit(tx, "ALERT_BASELINE", before, body)
        values = {
            "organization_id": tx.org,
            "baseline_id": baseline_id or uuid4(),
            "unit_id": body.unit_id,
            "metric_code": body.metric_code,
            "point_id": body.point_id,
            "value": body.value,
            "unit": body.unit,
            "status": "CANDIDATE",
            "provenance": body.provenance,
            "valid_from": body.valid_from,
            "valid_until": body.valid_until,
            "record_id": record_id,
            "created_by": tx.actor,
            "version": body.expected_version + 1,
            "confirmed_by": None,
            "confirmed_at": None,
            "position_snapshot": None,
        }
        if before:
            row = tx.one(
                "UPDATE farm.alert_baselines SET "
                "version=%s,value=%s,unit=%s,status='CANDIDATE',provenance=%s,"
                "valid_from=%s,valid_until=%s,confirmed_by=NULL,confirmed_at=NULL,"
                "position_snapshot=NULL WHERE "
                "organization_id=%s AND baseline_id=%s RETURNING *",
                (
                    values["version"],
                    body.value,
                    body.unit,
                    body.provenance,
                    body.valid_from,
                    body.valid_until,
                    tx.org,
                    baseline_id,
                ),
            )
        else:
            row = tx.insert("alert_baselines", values)
        _baseline_history(tx, row, revision, body.reason)
        return {**row, **receipt}

    return tx.command(
        f"alert-baseline-candidate:{baseline_id}" if baseline_id else "alert-baseline-candidate", body, apply
    )


def _baseline(tx, baseline_id, lock=False):
    row = tx.one(
        "SELECT * FROM farm.alert_baselines WHERE organization_id=%s AND baseline_id=%s"
        + (" FOR UPDATE" if lock else ""),
        (tx.org, baseline_id),
    )
    if not row:
        fail()
    tx.resource("unit", row["unit_id"])
    return row


def _baseline_history(tx, row, revision, reason):
    values = {key: value for key, value in row.items() if key != "created_at"}
    if values.get("position_snapshot") is not None:
        values["position_snapshot"] = Jsonb(serializable(values["position_snapshot"]))
    tx.insert(
        "alert_baseline_versions",
        values
        | {"created_at": datetime.now(UTC), "revision_id": revision["revision_id"], "reason": reason},
    )


def baseline_versions(tx, baseline_id):
    _read_baselines(tx)
    _baseline(tx, baseline_id)
    return {
        "items": tx.all(
            "SELECT * FROM farm.alert_baseline_versions WHERE organization_id=%s AND "
            "baseline_id=%s ORDER BY version DESC",
            (tx.org, baseline_id),
        )
    }


def confirm_baseline(tx, baseline_id, body):
    from .point_profiles import baseline_snapshot

    require(tx, "iot.alert_baselines.confirm")
    _baseline(tx, baseline_id)

    def apply():
        _lock(tx)
        before = _baseline(tx, baseline_id, lock=True)
        if before["version"] != body.expected_version:
            fail("VERSION_CONFLICT", "基线已有新版本，请重新读取", 409)
        if before["status"] not in {"CANDIDATE", "CONFIRMED"}:
            fail("VALIDATION_FAILED", "只有候选或已确认的固定基线可人工确认", 422)
        position = baseline_snapshot(tx, before["unit_id"], before.get("point_id"))
        record_id, revision, receipt = _action_audit(tx, "ALERT_BASELINE", before, body)
        row = tx.one(
            "UPDATE farm.alert_baselines SET "
            "version=version+1,status='CONFIRMED',confirmed_by=%s,confirmed_at=now(),position_snapshot=%s "
            "WHERE organization_id=%s AND baseline_id=%s AND version=%s RETURNING *",
            (tx.actor, Jsonb(serializable(position)), tx.org, baseline_id, body.expected_version),
        )
        _baseline_history(tx, row, revision, body.reason)
        return {**row, **receipt}

    return tx.command(f"alert-baseline-confirm:{baseline_id}", body, apply)


def _baseline_for_rule(tx, leaf, definition):
    row = tx.one(
        "SELECT * FROM farm.alert_baseline_versions WHERE organization_id=%s AND baseline_id=%s "
        "AND version=%s AND status='CONFIRMED'",
        (tx.org, leaf.get("baseline_id"), leaf.get("baseline_version")),
    )
    if (
        not row
        or str(row["unit_id"]) not in set(map(str, definition["unit_ids"]))
        or len(definition["unit_ids"]) != 1
        or row["metric_code"] != leaf["metric_code"]
        or (leaf.get("point_id") and str(row.get("point_id")) != str(leaf["point_id"]))
    ):
        fail("DEPENDENCY_NOT_READY", "基线必须为该塘、指标和测点已人工确认的固定版本", 409)
    tx.resource("unit", row["unit_id"])
    return row


def rule_baselines(tx, definition):
    return {
        (str(leaf["baseline_id"]), leaf["baseline_version"]): _baseline_for_rule(tx, leaf, definition)
        for leaf in leaves(definition["condition"])
        if leaf["statistic"] == "DEVIATION_PERCENT"
    }


def weather_sources(tx, station_id):
    from .alert_weather import sources
    from .alert_weather_observed import PREVIEW_WINDOW_MINUTES, latest_saved
    from .repository import FarmError

    value = sources(tx, station_id)
    observed = value["observed"]
    if value["permissions"]["can_read_weather"] and observed["point_ids"]:
        observed.update(preview_window_minutes=PREVIEW_WINDOW_MINUTES, items=[])
        try:
            # Preview SQL errors must roll back without discarding the authorized source metadata.
            with tx.connection.transaction():
                observed["items"] = latest_saved(tx, station_id, value["point_options"], observed["point_ids"])
        except FarmError as exc:
            if exc.status != 503:
                raise
            observed["preview_error"] = exc.message
        except psycopg.errors.RaiseException as exc:
            if exc.diag.message_primary == "HUAI_REASON:RESOURCE_NOT_FOUND":
                fail()
            raise
        except psycopg.errors.InsufficientPrivilege:
            fail("SCOPE_FORBIDDEN", "当前账号无权读取气象实测。", 403)
        except (psycopg.errors.QueryCanceled, psycopg.errors.UndefinedFunction,
                psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn):
            observed["preview_error"] = "气象实测预览暂不可读，请稍后重试。"
    return value


def forecast(tx, station_id, horizon_hours):
    from .alert_weather import forecast as read_forecast

    return read_forecast(tx, station_id, horizon_hours)


def explanation(tx, event_id):
    tx.require("iot.alerts.read")
    row = tx.one(
        "SELECT * FROM farm.pond_alert_events WHERE organization_id=%s AND event_id=%s AND NOT test_only",
        (tx.org, event_id),
    )
    if not row:
        fail()
    tx.resource("unit", row["unit_id"])
    presentation = alert_presentation.present(tx, {"items": [row]})
    location = presentation["items"][0]
    evidence = row.get("evidence", {})
    generation = row.get("notification_generation")
    muted = generation is not None and bool(tx.one(
        "SELECT 1 FROM farm.pond_alert_mutes WHERE organization_id=%s AND event_id=%s "
        "AND user_id=%s AND notification_generation=%s",
        (tx.org, row["event_id"], tx.actor, generation),
    ))
    return {
        "alert_id": row["event_id"],
        "notification_generation": generation,
        "muted": muted,
        "type_label": nutrient_risk.event_label(row, pond_alerts.TYPE_LABELS.get(row.get("alert_type"), "预警类型待核对")),
        "risk_assessment": nutrient_risk.event_assessment(row),
        **{
            key: location.get(key)
            for key in ("base_name", "pond_code", "pond_name", "show_base_name", "location_label")
        },
        "location_context": presentation["location_context"],
        **{
            key: row.get(key)
            for key in (
                "unit_id",
                "title",
                "severity",
                "status",
                "alert_type",
                "source_type",
                "rule_version",
                "triggered_at",
                "observed_at",
                "recovered_at",
            )
        },
        "summary": {
            "current_value": row.get("value"),
            "threshold": row["threshold_text"],
            "metric_label": row["metric_label"],
            "unit": row["unit"],
        },
        "condition_result": evidence.get("condition_result"),
        "matched_sources": evidence.get("matched_sources", []),
        "metric_options": koi_manual.company_metric_options(tx, pond_alerts.metric_options()),
        "evidence": evidence,
        "read_only": True,
    }


def plan(tx, unit_id):
    tx.resource("unit", unit_id)
    caps = permissions(tx)
    legacy = None
    if tx.is_company_permission_owner() or tx.permissions() & {"iot.alerts.read", "iot.alerts.configure"}:
        legacy = pond_alerts.rules(tx, unit_id)
    if not caps["can_read"] and legacy is None:
        require(tx, RULE_READ)
    selected = (
        [
            {**_public(tx, row), "read_only": True, "permissions": {"can_edit": False, "can_activate": False}}
            for row in _list(tx, execution_view=True)
            if str(unit_id)
            in set(map(str, (row.get("active_definition") or row["draft_definition"])["unit_ids"]))
        ]
        if caps["can_read"]
        else []
    )
    return {
        "unit_id": unit_id,
        "legacy": legacy,
        "rules": selected,
        "dependencies": [
            dep
            for row in selected
            for dep in dependencies(row["active_definition"] or row["draft_definition"])
        ],
        "issues": [],
        "permissions": caps,
    }


def overview(tx, *, unit_id=None, station_id=None):
    caps = permissions(tx)
    alerts_read = tx.is_company_permission_owner() or "iot.alerts.read" in tx.permissions()
    if not caps["can_read"] and not alerts_read:
        require(tx, RULE_READ)
    units = [
        row
        for row in _units(tx, unit_id=unit_id, station_id=station_id)
        if row["status"] == "ACTIVE" and row.get("station_status", "ACTIVE") == "ACTIVE"
    ]
    ids = [row["unit_id"] for row in units]
    states = (
        tx.all(
            "SELECT * FROM farm.company_alert_rule_states WHERE organization_id=%s "
            "AND unit_id=ANY(%s::uuid[]) AND NOT test_only",
            (tx.org, ids),
        )
        if caps["can_read"]
        else []
    )
    rule_rows = (
        [row for row in _list(tx, execution_view=True) if row["status"] == "ENABLED"]
        if caps["can_read"]
        else []
    )
    enabled = set()
    legacy_settings = (
        tx.all(
            "SELECT * FROM farm.pond_alert_settings WHERE organization_id=%s AND unit_id=ANY(%s::uuid[])",
            (tx.org, ids),
        )
        if alerts_read
        else []
    )
    legacy = {str(row["unit_id"]): row for row in legacy_settings}
    legacy_evaluations = (
        tx.all(
            "SELECT * FROM farm.pond_alert_evaluations WHERE organization_id=%s AND unit_id=ANY(%s::uuid[])",
            (tx.org, ids),
        )
        if alerts_read
        else []
    )
    legacy_checked = {str(row["unit_id"]): row for row in legacy_evaluations}
    protection = (
        tx.all(
            "SELECT * FROM farm.pond_species_alerts WHERE organization_id=%s AND unit_id=ANY(%s::uuid[])",
            (tx.org, ids),
        )
        if alerts_read
        else []
    )
    protection_by_unit = {str(row["unit_id"]): row for row in protection}
    _, standards = species_alerts._catalog(tx) if alerts_read else (None, [])
    for row in legacy_settings:
        if any(rule.get("enabled", True) for rule in row["rules"]):
            enabled.add(str(row["unit_id"]))
    summaries = []
    for row in rule_rows:
        applicable = {str(value) for value in row["active_definition"]["unit_ids"]} & {
            str(value) for value in ids
        }
        enabled |= applicable
        definition = row["active_definition"]
        if definition.get("species_ids") or definition.get("standard_ids"):
            applicable = {
                value
                for value in applicable
                if matching_entries(protection_by_unit.get(value, {}).get("entries", []), definition)
            }
        checked = [
            s
            for s in states
            if str(s["rule_id"]) == str(row["rule_id"])
            and s["rule_version"] == row["active_version"]
            and str(s["unit_id"]) in applicable
            and 0 <= (datetime.now(UTC) - s["evaluated_at"]).total_seconds() <= 60
        ]
        judged = {str(s["unit_id"]) for s in checked if s["result"].get("truth") in {"TRUE", "FALSE"}}
        summaries.append(
            {
                "rule_id": row["rule_id"],
                "title": row["title"],
                "active_version": row["active_version"],
                "applicable_units": len(applicable),
                "judgeable_units": len(judged),
                "unknown_units": len(applicable - judged),
            }
        )
    events = (
        tx.all(
            "SELECT e.*,e.event_id AS alert_id FROM farm.pond_alert_events e WHERE organization_id=%s "
            "AND unit_id=ANY(%s::uuid[]) AND status='ACTIVE' AND NOT test_only",
            (tx.org, ids),
        )
        if alerts_read
        else []
    )
    for event in events:
        event["type_label"] = nutrient_risk.event_label(event, pond_alerts.TYPE_LABELS[event["alert_type"]])
        event["risk_assessment"] = nutrient_risk.event_assessment(event)
    by_unit = []
    for row in units:
        active = [
            r for r in rule_rows if str(row["unit_id"]) in set(map(str, r["active_definition"]["unit_ids"]))
        ]
        assigned = active
        active = [
            rule
            for rule in assigned
            if not (
                rule["active_definition"].get("species_ids") or rule["active_definition"].get("standard_ids")
            )
            or matching_entries(
                protection_by_unit.get(str(row["unit_id"]), {}).get("entries", []), rule["active_definition"]
            )
        ]
        checked = [
            s
            for s in states
            if str(s["unit_id"]) == str(row["unit_id"])
            and any(
                str(r["rule_id"]) == str(s["rule_id"]) and r["active_version"] == s["rule_version"]
                for r in active
            )
            and 0 <= (datetime.now(UTC) - s["evaluated_at"]).total_seconds() <= 60
        ]
        known = {str(s["rule_id"]) for s in checked if s["result"].get("truth") in {"TRUE", "FALSE"}}
        setting = legacy.get(str(row["unit_id"]))
        basic = [rule for rule in setting["rules"] if rule.get("enabled", True)] if setting else []
        old_check = legacy_checked.get(str(row["unit_id"]))
        basic_unknown = bool(basic) and (
            not old_check
            or old_check["sensor_count"] == 0
            or not 0 <= (datetime.now(UTC) - old_check["evaluated_at"]).total_seconds() <= 60
        )
        issues = [issue for state in checked for issue in state["result"].get("missing", [])]
        protected = protection_by_unit.get(str(row["unit_id"]))
        if setting:
            coverage = species_alerts.ranges(
                protected["entries"] if protected else [],
                standards,
                setting.get("base_rules") or setting["rules"],
                bool(protected and any(entry.get("source_issue") for entry in protected["entries"])),
            )
            issues.extend(coverage["missing"] + coverage["conflicts"])
        if basic_unknown:
            issues.append({"reason_code": "BASIC_EVALUATION_MISSING", "message": "基础界限尚无当前有效评价"})
        elif basic and old_check and old_check["stale_count"]:
            issues.append({"reason_code": "BASIC_SENSOR_STALE", "message": "部分基础探头数据已过期"})
        if caps["can_read"] and alerts_read and not assigned and not basic:
            issues.append({"reason_code": "NO_ACTIVE_PLAN", "message": "该塘尚未启用有效方案"})
        evaluated_times = [
            state["evaluated_at"] for state in states if str(state["unit_id"]) == str(row["unit_id"])
        ]
        if old_check:
            evaluated_times.append(old_check["evaluated_at"])
        by_unit.append(
            {
                **{k: row[k] for k in ("unit_id", "station_id", "base_name", "code", "name")},
                "enabled_rule_count": len(active) + len(basic) if caps["can_read"] and alerts_read else None,
                "unknown_rule_count": len(active) - len(known) + (len(basic) if basic_unknown else 0)
                if caps["can_read"] and alerts_read
                else None,
                "last_evaluated_at": max(evaluated_times, default=None),
                "issues": issues,
            }
        )
    return {
        "permissions": caps,
        "summary": {
            "enabled_units": len(enabled) if caps["can_read"] and alerts_read else None,
            "incomplete_units": sum(bool(row["unknown_rule_count"]) or bool(row["issues"]) for row in by_unit)
            if caps["can_read"] and alerts_read
            else None,
            "abnormal_units": len({str(e["unit_id"]) for e in events if e["alert_type"] != "FORECAST"})
            if alerts_read
            else None,
            "forecast_risk_units": len({str(e["unit_id"]) for e in events if e["alert_type"] == "FORECAST"})
            if alerts_read
            else None,
        },
        "units": by_unit,
        "rules": summaries,
        "active_alerts": events[:200] if alerts_read else None,
        "active_alerts_has_more": len(events) > 200 if alerts_read else None,
        "evaluated_at": max((s["evaluated_at"] for s in states), default=None),
    }
