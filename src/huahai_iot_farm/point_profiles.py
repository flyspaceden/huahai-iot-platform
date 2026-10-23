"""塘内测点属性的实际时间线；独立配置权限，不改变设备或采集归属。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field, model_validator

from . import models as m
from .repository import digest, fail, serializable
from .rule_engine import instant

READ = "iot.alert_points.read"
CONFIGURE = "iot.alert_points.configure"
MAX_CONTEXT_ROWS = 2000


class ProfileSave(m.Command):
    expected_version: int = Field(strict=True, ge=0)
    point_id: UUID
    operation: Literal["CREATE", "CORRECT", "VOID"]
    change_id: UUID | None = None
    expected_change_version: int | None = Field(default=None, strict=True, ge=1)
    actual_at: datetime | None = None
    measurement_role: str | None = Field(default=None, min_length=1, max_length=100)
    layer: str | None = Field(default=None, min_length=1, max_length=100)
    depth_m: str | None = Field(
        default=None, pattern=r"^(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,12})?$", max_length=32
    )
    position_action: Literal["INITIAL", "MOVE"] | None = None
    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def complete(self):
        if self.operation == "CREATE":
            if self.change_id is not None or self.expected_change_version is not None:
                raise ValueError("新增测点变化由系统生成编号")
            if self.position_action is None:
                raise ValueError("请选择建立档案或实际换层")
        elif self.change_id is None or self.expected_change_version is None:
            raise ValueError("更正或撤销须核对原变化及版本")
        elif self.position_action is not None:
            raise ValueError("更正不改变位置事件类型；实际移动请另记换层")
        if self.operation == "VOID":
            if any(
                value is not None
                for value in (
                    self.actual_at,
                    self.measurement_role,
                    self.layer,
                    self.depth_m,
                    self.position_action,
                )
            ):
                raise ValueError("撤销不接受替换属性")
        else:
            if self.actual_at is None or self.actual_at.tzinfo is None:
                raise ValueError("实际位置时间必须含时区")
            if self.actual_at > datetime.now(UTC):
                raise ValueError("只能记录已经发生的位置变化")
        return self


def permissions(tx):
    owner = tx.is_company_permission_owner()
    permitted = tx.permissions()
    return {
        "can_read": owner or bool(permitted & {READ, CONFIGURE}),
        "can_configure": owner or CONFIGURE in permitted,
    }


def require(tx, *, configure=False, options_only=False):
    tx.membership()
    if tx.is_company_permission_owner():
        return
    allowed = {CONFIGURE} if configure else {READ, CONFIGURE}
    if options_only:
        allowed |= {"iot.alert_rules.read", "iot.alert_rules.edit", "iot.alert_rules.activate"}
    if not tx.permissions() & allowed:
        tx.require(CONFIGURE if configure else READ)


def _unit(tx, unit_id):
    row = tx.resource("unit", unit_id)
    if row["unit_type"] != "POND":
        fail("VALIDATION_FAILED", "测点水层档案仅适用于塘口", 422)
    return row


def metadata(tx, unit_id, at=None):
    _unit(tx, unit_id)
    try:
        value = (
            tx.one("SELECT farm.alert_point_metadata(%s,clock_timestamp()) AS items", (unit_id,))
            if at is None
            else tx.one("SELECT farm.alert_point_metadata(%s,%s) AS items", (unit_id, at))
        )
    except psycopg.errors.RaiseException as error:
        if error.diag.message_primary == "HUAI_REASON:RESOURCE_NOT_FOUND":
            fail()
        fail("DEPENDENCY_NOT_READY", "测点归属元数据暂不能完整读取，请稍后重试", 503)
    rows = value.get("items") if isinstance(value, dict) else None
    if not isinstance(rows, list) or len(rows) > MAX_CONTEXT_ROWS:
        fail("DEPENDENCY_NOT_READY", "测点归属元数据不完整，不能推断水层", 503)
    return rows


def _database_now(tx):
    row = tx.one("SELECT clock_timestamp() AS current_at")
    try:
        return instant(row["current_at"])
    except (KeyError, TypeError, ValueError):
        fail("DEPENDENCY_NOT_READY", "数据库时间未能核实，不能推断当前位置", 503)


def options(tx, unit_id=None):
    require(tx, options_only=True)
    scope, params = tx.scope_sql("unit", "u")
    rows = tx.all(
        "SELECT u.unit_id,u.station_id,u.code,u.name,s.name AS base_name "
        "FROM farm.production_units u JOIN iot.stations s USING(organization_id,station_id) "
        f"WHERE u.organization_id=%s AND ({scope}) AND u.unit_type='POND' "
        "ORDER BY s.name,u.code,u.unit_id",
        [tx.org, *params],
    )
    result = {"unit_options": rows, "permissions": permissions(tx)}
    if unit_id is not None:
        result["unit_id"] = unit_id
        result["points"] = [
            {
                key: row.get(key)
                for key in ("point_id", "name", "metric_codes", "channel_options", "attribution_state")
            }
            for row in metadata(tx, unit_id)
        ]
    return result


def load_context(tx, unit_id):
    _unit(tx, unit_id)
    changes = tx.all(
        "SELECT v.* FROM farm.alert_point_profile_changes c "
        "JOIN farm.alert_point_profile_versions v USING(organization_id,unit_id,point_id,change_id) "
        "WHERE c.organization_id=%s AND c.unit_id=%s AND v.version=c.current_version "
        "ORDER BY v.actual_at,v.change_id LIMIT 2001",
        (tx.org, unit_id),
    )
    bindings = tx.all(
        "SELECT binding_id,point_id,valid_from,valid_until FROM farm.unit_point_bindings "
        "WHERE organization_id=%s AND unit_id=%s ORDER BY valid_from,binding_id LIMIT 2001",
        (tx.org, unit_id),
    )
    if len(changes) > MAX_CONTEXT_ROWS or len(bindings) > MAX_CONTEXT_ROWS:
        fail("DEPENDENCY_NOT_READY", "测点位置历史超过本次安全读取范围，不能截断判断", 503)
    return {"changes": changes, "legacy_bindings": bindings}


def _anchor(proof):
    if not isinstance(proof, dict):
        return None
    if proof.get("managed") is True:
        if (
            proof.get("resolution_state") != "RESOLVED"
            or not proof.get("physical_asset_id")
            or not proof.get("effective_from")
        ):
            return None
        try:
            return digest(
                {
                    "managed": True,
                    "physical_asset_id": proof["physical_asset_id"],
                    "effective_from": instant(proof["effective_from"]).isoformat(),
                }
            )
        except (ValueError, TypeError):
            return None
    if proof.get("managed") is False and proof.get("binding_id") and proof.get("valid_from"):
        try:
            return digest(
                {
                    "managed": False,
                    "binding_id": proof["binding_id"],
                    "valid_from": instant(proof["valid_from"]).isoformat(),
                }
            )
        except (ValueError, TypeError):
            return None
    return None


def resolve_profile(unit_id, point_id, at, context, attribution):
    """最新更正覆盖旧版本；同一实际时点有两项变化时保留未知，不按写入顺序猜。"""
    at = instant(at)
    all_rows = [
        row
        for row in context.get("changes", [])
        if str(row.get("unit_id")) == str(unit_id)
        and str(row.get("point_id")) == str(point_id)
        and row.get("operation") != "VOID"
    ]
    rows = [row for row in all_rows if instant(row["actual_at"]) <= at]
    moves = [row for row in rows if row.get("position_action") == "MOVE"]
    edges = [instant(row["actual_at"]) for row in all_rows if instant(row["actual_at"]) > at]
    position_edges = [
        instant(row["actual_at"])
        for row in all_rows
        if row.get("position_action") == "MOVE" and instant(row["actual_at"]) > at
    ]
    if isinstance(attribution, dict):
        for key in ("effective_until", "valid_until"):
            if attribution.get(key) is not None:
                edges.append(instant(attribution[key]))
                position_edges.append(instant(attribution[key]))
    anchor = _anchor(attribution)
    result = {
        "state": "NOT_CONFIGURED",
        "position_epoch": digest({"attribution_epoch": anchor, "move_epoch": None}) if anchor else None,
        "profile_epoch": None,
        "change_id": None,
        "profile_version": None,
        "position_action": None,
        "has_moved": bool(moves),
        "attribution_epoch": anchor,
        "valid_until": min(edges).isoformat() if edges else None,
        "position_valid_until": min(position_edges).isoformat() if position_edges else None,
    }
    if not anchor:
        return result | {"state": "UNPROVEN"}
    if not rows:
        return result
    last_at = max(instant(row["actual_at"]) for row in rows)
    chosen = [row for row in rows if instant(row["actual_at"]) == last_at]
    if len(chosen) != 1:
        return result | {"state": "CONFLICT"}
    row = chosen[0]
    movement = None
    if moves:
        last_move = max(instant(move["actual_at"]) for move in moves)
        selected_moves = [move for move in moves if instant(move["actual_at"]) == last_move]
        if len(selected_moves) != 1:
            return result | {"state": "CONFLICT"}
        movement = selected_moves[0]
        if row["position_action"] == "INITIAL":
            return result | {
                "state": "CONFLICT",
                "position_epoch": digest(
                    {"move_epoch": movement["position_epoch"], "attribution_epoch": anchor}
                ),
                "movement_actual_at": movement["actual_at"],
            }
    profile_anchor = _anchor(row.get("attribution_snapshot"))
    if profile_anchor != anchor:
        return result | {"state": "UNPROVEN", "has_moved": True}
    return result | {
        "state": "RESOLVED",
        "position_epoch": digest(
            {
                "move_epoch": movement["position_epoch"] if movement else None,
                "attribution_epoch": anchor,
            }
        ),
        "profile_epoch": str(movement["position_epoch"] if movement else row["position_epoch"]),
        "change_id": str(row["change_id"]),
        "profile_version": row["version"],
        "position_action": row["position_action"],
        "movement_actual_at": movement["actual_at"] if movement else None,
        "actual_at": row["actual_at"],
        "recorded_at": row.get("recorded_at"),
        "measurement_role": row["measurement_role"],
        "layer": row["layer"],
        "depth_m": row["depth_m"],
        "depth_reference": "WATER_SURFACE_DOWN",
        "depth_unit": "m",
    }


def project_rows(unit_id, rows, context):
    result = []
    for original in rows:
        row = {key: value for key, value in original.items() if key != "measurement_role"}
        point_id, at = row.get("point_id"), row.get("observed_at")
        if point_id is None or at is None:
            row["point_profile"] = {"state": "UNPROVEN", "position_epoch": None, "has_moved": False}
            result.append(row)
            continue
        proof = row.get("collection_provenance")
        if not isinstance(proof, dict) or proof.get("managed") is not True:
            matches = [
                binding
                for binding in context.get("legacy_bindings", [])
                if str(binding["point_id"]) == str(point_id)
                and instant(binding["valid_from"]) <= instant(at)
                and (binding.get("valid_until") is None or instant(binding["valid_until"]) > instant(at))
            ]
            proof = {"managed": False, **matches[0]} if len(matches) == 1 else None
        profile = resolve_profile(unit_id, point_id, at, context, proof)
        row["point_profile"] = profile
        if profile["state"] == "RESOLVED" and profile.get("measurement_role"):
            row["measurement_role"] = profile["measurement_role"]
        result.append(row)
    return result


def project_inputs(tx, unit_id, rows):
    return project_rows(unit_id, rows, load_context(tx, unit_id))


def public_change(row):
    proof = row.get("attribution_snapshot")
    return {
        **row,
        "attribution_snapshot": {
            key: proof[key]
            for key in (
                "managed",
                "resolution_state",
                "physical_asset_id",
                "effective_from",
                "effective_until",
                "binding_id",
                "valid_from",
                "valid_until",
            )
            if isinstance(proof, dict) and key in proof
        },
        "review_state": "NONE",
    }


def read(tx, unit_id):
    require(tx)
    unit = _unit(tx, unit_id)
    context = load_context(tx, unit_id)
    now = _database_now(tx)
    versions = {
        str(row["point_id"]): row["version"]
        for row in tx.all(
            "SELECT point_id,version FROM farm.alert_point_profiles WHERE organization_id=%s AND unit_id=%s",
            (tx.org, unit_id),
        )
    }
    points = []
    for row in metadata(tx, unit_id, now):
        point = str(row["point_id"])
        profile = resolve_profile(unit_id, point, now, context, row.get("attribution"))
        points.append(
            {
                key: row.get(key)
                for key in ("point_id", "name", "metric_codes", "channel_options", "attribution_state")
            }
            | {
                "version": versions.get(point, 0),
                "can_initialize": not any(
                    str(change["point_id"]) == point and change["operation"] != "VOID"
                    for change in context["changes"]
                ),
                "current_profile": profile if profile["state"] == "RESOLVED" else None,
                "profile_state": profile["state"],
            }
        )
    current_points = {str(point["point_id"]) for point in points}
    for index, point_id in enumerate(sorted(set(versions) - current_points), 1):
        changes = [row for row in context["changes"] if str(row["point_id"]) == point_id]
        last = (
            max(changes, key=lambda row: instant(row.get("recorded_at") or row["actual_at"]))
            if changes
            else {}
        )
        historical_label = last.get("layer") or last.get("measurement_role")
        points.append(
            {
                "point_id": point_id,
                "name": f"历史测点{index}" + (f" · {historical_label}" if historical_label else ""),
                "metric_codes": [],
                "channel_options": [],
                "version": versions[point_id],
                "can_initialize": False,
                "attribution_state": "NOT_CURRENT",
                "current_profile": None,
                "profile_state": "NOT_CURRENT",
            }
        )
    setting = tx.one(
        "SELECT business_timezone,version FROM farm.site_settings WHERE organization_id=%s AND station_id=%s",
        (tx.org, unit["station_id"]),
    )
    return {
        "unit_id": unit_id,
        "points": points,
        "changes": [public_change(row) for row in context["changes"]],
        "permissions": permissions(tx),
        "depth_reference": "WATER_SURFACE_DOWN",
        "depth_unit": "m",
        "business_timezone": setting["business_timezone"] if setting else None,
        "timezone_version": setting["version"] if setting else None,
    }


def versions(tx, unit_id, point_id):
    require(tx)
    _unit(tx, unit_id)
    head = tx.one(
        "SELECT version FROM farm.alert_point_profiles "
        "WHERE organization_id=%s AND unit_id=%s AND point_id=%s",
        (tx.org, unit_id, point_id),
    )
    if not head:
        fail()
    rows = tx.all(
        "SELECT * FROM farm.alert_point_profile_versions "
        "WHERE organization_id=%s AND unit_id=%s AND point_id=%s "
        "ORDER BY recorded_at DESC,change_id,version DESC LIMIT 2001",
        (tx.org, unit_id, point_id),
    )
    if len(rows) > MAX_CONTEXT_ROWS:
        fail("DEPENDENCY_NOT_READY", "测点版本过多，不能返回截断历史", 503)
    return {
        "unit_id": unit_id,
        "point_id": point_id,
        "version": head["version"],
        "items": [public_change(row) for row in rows],
    }


def save(tx, unit_id, body):
    require(tx, configure=True)
    _unit(tx, unit_id)

    def apply():
        tx.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            (f"alert-point:{tx.org}:{unit_id}:{body.point_id}",),
        )
        head = tx.one(
            "SELECT * FROM farm.alert_point_profiles "
            "WHERE organization_id=%s AND unit_id=%s AND point_id=%s FOR UPDATE",
            (tx.org, unit_id, body.point_id),
        )
        if (head["version"] if head else 0) != body.expected_version:
            fail("VERSION_CONFLICT", "测点档案已有新版本，请重新读取", 409)
        before = None
        if body.operation != "CREATE":
            before = tx.one(
                "SELECT v.* FROM farm.alert_point_profile_changes c JOIN farm.alert_point_profile_versions v "
                "USING(organization_id,unit_id,point_id,change_id) "
                "WHERE c.organization_id=%s AND c.unit_id=%s "
                "AND c.point_id=%s AND c.change_id=%s AND v.version=c.current_version FOR UPDATE OF c",
                (tx.org, unit_id, body.point_id, body.change_id),
            )
            if not before or before["version"] != body.expected_change_version:
                fail("VERSION_CONFLICT", "该位置变化已有新版本，请重新读取", 409)
            if before["operation"] == "VOID":
                fail("VALIDATION_FAILED", "已撤销变化不能再次更正，请另建位置变化", 422)
        actual_at = before["actual_at"] if body.operation == "VOID" else body.actual_at
        if instant(actual_at) > datetime.now(UTC):
            fail("VALIDATION_FAILED", "只能记录已经发生的位置变化", 422)
        point = (
            next(
                (
                    row
                    for row in metadata(tx, unit_id, actual_at)
                    if str(row["point_id"]) == str(body.point_id)
                ),
                None,
            )
            if body.operation != "VOID"
            else None
        )
        if body.operation != "VOID" and (not point or point.get("attribution_state") != "RESOLVED"):
            fail(
                "DEPENDENCY_NOT_READY", "该时点测点归属未核实，请先在设备换塘中更正，不能用水层档案换塘", 409
            )
        if body.operation == "CREATE" and body.position_action == "INITIAL":
            active = tx.one(
                "SELECT 1 FROM farm.alert_point_profile_changes c JOIN farm.alert_point_profile_versions v "
                "USING(organization_id,unit_id,point_id,change_id) "
                "WHERE c.organization_id=%s AND c.unit_id=%s "
                "AND c.point_id=%s AND v.version=c.current_version AND v.operation<>'VOID' LIMIT 1",
                (tx.org, unit_id, body.point_id),
            )
            if active:
                fail("VALIDATION_FAILED", "已有位置档案；实际移动请登记换层，错字请更正原记录", 422)
        change_id = before["change_id"] if before else uuid4()
        change_version = before["version"] + 1 if before else 1
        if not head:
            tx.insert(
                "alert_point_profiles",
                {"organization_id": tx.org, "unit_id": unit_id, "point_id": body.point_id, "version": 1},
            )
        else:
            tx.execute(
                "UPDATE farm.alert_point_profiles SET version=version+1 "
                "WHERE organization_id=%s AND unit_id=%s AND point_id=%s",
                (tx.org, unit_id, body.point_id),
            )
        if before:
            tx.execute(
                "UPDATE farm.alert_point_profile_changes SET current_version=%s "
                "WHERE organization_id=%s AND unit_id=%s AND point_id=%s AND change_id=%s",
                (change_version, tx.org, unit_id, body.point_id, change_id),
            )
        else:
            tx.insert(
                "alert_point_profile_changes",
                {
                    "organization_id": tx.org,
                    "unit_id": unit_id,
                    "point_id": body.point_id,
                    "change_id": change_id,
                    "current_version": 1,
                },
            )
        values = {
            "organization_id": tx.org,
            "unit_id": unit_id,
            "point_id": body.point_id,
            "change_id": change_id,
            "version": change_version,
            "operation": body.operation,
            "position_epoch": before["position_epoch"] if before else uuid4(),
            "position_action": before["position_action"] if before else body.position_action,
            "actual_at": actual_at,
            "changed_by": tx.actor,
            "reason": body.reason,
            "attribution_snapshot": Jsonb(
                serializable(
                    before["attribution_snapshot"] if body.operation == "VOID" else point["attribution"]
                )
            ),
        }
        for key in ("measurement_role", "layer", "depth_m"):
            values[key] = before[key] if body.operation == "VOID" else getattr(body, key)
        row = tx.insert("alert_point_profile_versions", values)
        return {
            "unit_id": unit_id,
            "point_id": body.point_id,
            "version": body.expected_version + 1,
            "change": public_change(row),
            "review_state": "NONE",
        }

    result = tx.command(f"alert-point-profile:{unit_id}:{body.point_id}", body, apply)
    return result | {"change": public_change(result["change"])}


def baseline_snapshot(tx, unit_id, point_id=None):
    """人工确认只冻结确认时位置；不反推有效窗、不重写旧版本。"""
    now = _database_now(tx)
    context = load_context(tx, unit_id)
    points = {}
    for row in metadata(tx, unit_id, now):
        if point_id is not None and str(row["point_id"]) != str(point_id):
            continue
        if row.get("attribution_state") != "RESOLVED":
            if point_id is not None:
                fail("DEPENDENCY_NOT_READY", "该测点当前位置归属待核对，不能确认基线", 409)
            points[str(row["point_id"])] = {"state": "UNPROVEN", "position_epoch": None, "has_moved": False}
            continue
        points[str(row["point_id"])] = resolve_profile(
            unit_id, row["point_id"], now, context, row.get("attribution")
        )
    if point_id is not None and str(point_id) not in points:
        fail("DEPENDENCY_NOT_READY", "该测点当前未归属本塘，不能确认基线", 409)
    return {"schema_version": 1, "confirmed_position_at": now.isoformat(), "points": points}


def validate_baseline_point(tx, unit_id, point_id, valid_from, valid_until):
    if tx.one(
        "SELECT 1 FROM farm.unit_point_bindings WHERE organization_id=%s AND unit_id=%s "
        "AND point_id=%s AND valid_from<=%s AND (valid_until IS NULL OR valid_until>=%s)",
        (tx.org, unit_id, point_id, valid_from, valid_until),
    ):
        return
    at = min(valid_from, _database_now(tx))
    point = next((row for row in metadata(tx, unit_id, at) if str(row["point_id"]) == str(point_id)), None)
    proof = point.get("attribution") if isinstance(point, dict) else None
    start = proof.get("effective_from", proof.get("valid_from")) if isinstance(proof, dict) else None
    end = proof.get("effective_until", proof.get("valid_until")) if isinstance(proof, dict) else None
    if (
        not point
        or point.get("attribution_state") != "RESOLVED"
        or start is None
        or instant(start) > valid_from
        or end is not None
        and instant(end) < valid_until
    ):
        fail("VALIDATION_FAILED", "基线测点在有效时段内不属于该塘", 422)


def baseline_status(baseline, current):
    from .rule_engine import _baseline_position_issue

    if baseline.get("status") != "CONFIRMED":
        return {"state": "CANDIDATE", "points": []}
    selected = current.get("points", {})
    if baseline.get("point_id") is not None:
        point = str(baseline["point_id"])
        selected = {point: selected.get(point)}
    points = []
    for point_id, profile in selected.items():
        issue = _baseline_position_issue(
            baseline, {"point_id": point_id, "point_profile": profile or {"state": "UNPROVEN"}}
        )
        points.append(
            {"point_id": point_id, "state": "RECONFIRM_REQUIRED" if issue else "READY", "message": issue}
        )
    ready = sum(row["state"] == "READY" for row in points)
    state = (
        "UNKNOWN"
        if not points
        else "READY"
        if ready == len(points)
        else "PARTIAL"
        if ready
        else "RECONFIRM_REQUIRED"
    )
    return {"state": state, "points": points}
