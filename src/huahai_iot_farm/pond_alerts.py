"""塘口持续预警：可配置规则、事实质量门、持久事件和事务发件箱。

读取页面不启动评价；评价由显式 worker 调用。通知仅是投递状态，不代表用户已读。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from pydantic import Field, field_validator, model_validator

from huahai_iot.metric_catalog import current_snapshot

from . import koi_manual, nutrient_risk
from . import models as m
from .repository import digest, fail, serializable


def get_metric(code):
    return current_snapshot().get_metric(code)


def metric_reference_valid(reading, metric_code=None):
    code = reading.get('metric_code', metric_code)
    if metric_code is not None and code != metric_code:
        return False
    binding = current_snapshot().get(code)
    if binding is None or get_metric(code) is None:
        return False
    if binding.legacy:
        return True
    frozen = reading.get('metric_binding')
    return (isinstance(frozen, dict) and frozen.get('metric_code') == binding.definition.code
            and frozen.get('metric_semantic_hash') == binding.semantic_hash
            and frozen.get('metric_unit') == binding.definition.unit
            and isinstance(frozen.get('metric_version_id'), str))



TYPE_LABELS = {
    "LOW": "数值偏低", "HIGH": "数值偏高", "OFFLINE": "数据中断",
    "DATA_QUALITY": "数据待核验", "RULE": "组合条件预警", "FORECAST": "预测风险",
}


class AlertRule(m.Input):
    rule_id: UUID
    metric_code: int = Field(strict=True)
    enabled: bool = True
    lower: m.ReferenceNumber | None = None
    upper: m.ReferenceNumber | None = None
    recovery_lower: m.ReferenceNumber | None = None
    recovery_upper: m.ReferenceNumber | None = None
    severity: Literal["WARNING", "CRITICAL"]
    sustain_seconds: int = Field(strict=True, ge=0, le=86400)
    recovery_seconds: int = Field(strict=True, ge=0, le=86400)
    stale_after_seconds: int = Field(strict=True, ge=1, le=604800)

    @model_validator(mode="after")
    def validate_rule(self):
        binding = current_snapshot().get(self.metric_code)
        if binding is None or not binding.definition.is_numeric:
            raise ValueError("只能配置已登记数值指标")
        if self.lower is None and self.upper is None:
            raise ValueError("请至少设置一个上限或下限")
        low = Decimal(self.lower) if self.lower is not None else None
        high = Decimal(self.upper) if self.upper is not None else None
        if low is not None and high is not None and low >= high:
            raise ValueError("下限必须小于上限")
        if self.recovery_lower is not None and (low is None or Decimal(self.recovery_lower) < low):
            raise ValueError("低值恢复线必须存在对应下限，且不得低于下限")
        if self.recovery_upper is not None and (high is None or Decimal(self.recovery_upper) > high):
            raise ValueError("高值恢复线必须存在对应上限，且不得高于上限")
        recovery_low = Decimal(self.recovery_lower or self.lower) if self.lower is not None else None
        recovery_high = Decimal(self.recovery_upper or self.upper) if self.upper is not None else None
        if recovery_low is not None and recovery_high is not None and recovery_low > recovery_high:
            raise ValueError("恢复区间不能为空")
        return self


class NotificationPolicy(m.Input):
    mode: Literal["DISABLED", "ALL_AUTHORIZED"] = "DISABLED"
    recipient_user_ids: list[UUID] = Field(default_factory=list, max_length=200)
    repeat_seconds: int | None = Field(default=None, strict=True, ge=60, le=604800)

    @field_validator("recipient_user_ids")
    @classmethod
    def unique_recipients(cls, values):
        if values:
            raise ValueError("本期按所有有权查看该塘预警的成员通知，不单独指定接收人")
        return values


class BaseAlertRule(AlertRule):
    @model_validator(mode="after")
    def validate_rule(self):
        # 本塘可完全继承鱼种范围；只有正式编译产物要求至少一个实际界限。
        binding = current_snapshot().get(self.metric_code)
        if binding is None or not binding.definition.is_numeric:
            raise ValueError("只能配置已登记数值指标")
        if self.lower is not None and self.upper is not None and Decimal(self.lower) >= Decimal(self.upper):
            raise ValueError("本塘下限必须小于上限；混养交集冲突由系统分别保护")
        return self


class AlertRulesSave(m.Command):
    expected_version: int = Field(strict=True, ge=0)
    rules: list[BaseAlertRule] = Field(max_length=24)
    notification_policy: NotificationPolicy

    @model_validator(mode="after")
    def distinct_rules(self):
        if len({r.rule_id for r in self.rules}) != len(self.rules):
            raise ValueError("规则编号不能重复")
        if len({r.metric_code for r in self.rules}) > 12:
            raise ValueError("单塘最多配置12种指标")
        return self


def _now(value=None):
    value = value or datetime.now(UTC)
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("评价时间必须含时区")
    return value.astimezone(UTC)


def instant(value):
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return value.astimezone(UTC) if isinstance(value, datetime) and value.tzinfo is not None else None


def metric_options():
    return current_snapshot().metric_options()

def changed_rule_ids(before, after):
    """设置版本不是规则语义；仅原有规则被改、停用或移除时退役对应风险。"""
    current = {str(rule["rule_id"]): rule for rule in after}
    return [str(rule["rule_id"]) for rule in before if current.get(str(rule["rule_id"])) != rule]


def rule_effective_since(tx, unit, rule, previous, *, same_settings=False):
    cached = [instant(state.get("_rule_started_at")) for state in previous.values()]
    cached = [at for at in cached if at is not None]
    if cached and same_settings:
        return min(cached)
    snapshot = Jsonb(rule.model_dump(mode="json"))
    row = tx.one(
        """SELECT a.created_at FROM farm.pond_alert_setting_audits a
 WHERE a.organization_id=%s AND a.unit_id=%s
 AND EXISTS(SELECT 1 FROM jsonb_array_elements(a.new_value->'rules') r WHERE r=%s)
 AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(
 coalesce(a.previous_value->'rules','[]'::jsonb)) r WHERE r=%s)
 ORDER BY a.created_at DESC,a.audit_id DESC LIMIT 1""",
        (tx.org, unit["unit_id"], snapshot, snapshot),
    )
    return row["created_at"] if row else unit["first_configured_at"]


def rules(tx, unit_id):
    if not tx.is_company_permission_owner() and not tx.permissions() & {
        "iot.alerts.read",
        "iot.alerts.configure",
    }:
        tx.require("iot.alerts.read")
    tx.resource("unit", unit_id)
    row = tx.one(
        "SELECT * FROM farm.pond_alert_settings WHERE organization_id=%s AND unit_id=%s", (tx.org, unit_id)
    )
    return {
        "unit_id": unit_id,
        "version": row["version"] if row else 0,
        "rules": row["rules"] if row else [],
        "base_rules": ((row["base_rules"] if row.get("base_rules") is not None else row["rules"])
                       if row else []),
        "notification_policy": row["notification_policy"]
        if row
        else NotificationPolicy(mode="ALL_AUTHORIZED").model_dump(),
        "metric_options": koi_manual.company_metric_options(tx, metric_options()),
        "channels": {"screen": "AVAILABLE", "miniapp": "CONFIGURATION_REQUIRED"},
        "protection_summary": _protection_summary(tx, unit_id, row),
    }


def save_rules(tx, unit_id, body):
    if not tx.is_company_permission_owner():
        tx.require("iot.alerts.configure")
    tx.resource("unit", unit_id)
    # 非锦鲤公司不能配锦鲤专用指标（目录里也不给它看）
    koi_manual.require_company_metrics(tx, [r.metric_code for r in body.rules], "只能配置已登记数值指标")

    def save():
        from . import species_alerts

        species_alerts._lock(tx)
        tx.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"pond-alert-rules:{tx.org}:{unit_id}",)
        )
        before = tx.one(
            "SELECT * FROM farm.pond_alert_settings WHERE organization_id=%s AND unit_id=%s",
            (tx.org, unit_id),
        )
        if (before["version"] if before else 0) != body.expected_version:
            fail("VERSION_CONFLICT", "预警规则已有新版，请刷新", 409)
        base_rules = [r.model_dump(mode="json") for r in body.rules]
        protection = species_alerts.summary(tx, unit_id, base_rules)
        known = {r["metric_code"] for r in protection["effective_ranges"]
                 if r.get("lower") is not None or r.get("upper") is not None}
        if any(r["enabled"] and r["lower"] is None and r["upper"] is None
               and r["metric_code"] not in known for r in base_rules):
            fail("PARAMETERS_MISSING", "继承预警范围前请先设置该指标的鱼种标准", 422)
        old_base = ((before["base_rules"] if before.get("base_rules") is not None else before["rules"])
                    if before else [])
        previous_by_id = {str(rule['rule_id']): rule for rule in old_base}
        for rule in base_rules:
            if get_metric(rule['metric_code']) is None and rule != previous_by_id.get(str(rule['rule_id'])):
                fail('DEPENDENCY_NOT_READY', '新增或修改的规则须使用当前可执行指标', 409)
        species_alerts.validate_tightening(base_rules, old_base, protection)
        compiled = species_alerts.stabilize_rules(species_alerts.compose_rules(base_rules, protection),
                                                 before["rules"] if before else [])
        policy = body.notification_policy.model_dump(mode="json")
        if policy["recipient_user_ids"]:
            found = tx.all(
                """SELECT user_id FROM farm.company_memberships WHERE organization_id=%s
 AND user_id=ANY(%s::uuid[]) AND status='ACTIVE'""",
                (tx.org, policy["recipient_user_ids"]),
            )
            if len(found) != len(policy["recipient_user_ids"]):
                fail("VALIDATION_FAILED", "接收人必须是本公司有效成员", 422)
        row = tx.one(
            """INSERT INTO farm.pond_alert_settings
 (organization_id,unit_id,version,rules,base_rules,notification_policy,updated_by)
 VALUES(%s,%s,1,%s,%s,%s,%s) ON CONFLICT(organization_id,unit_id) DO UPDATE SET
 version=farm.pond_alert_settings.version+1,rules=excluded.rules,notification_policy=excluded.notification_policy,
 base_rules=excluded.base_rules,updated_by=excluded.updated_by,updated_at=now() RETURNING *""",
            (
                tx.org,
                unit_id,
                Jsonb(compiled),
                Jsonb(base_rules),
                Jsonb(policy),
                tx.actor,
            ),
        )
        tx.insert(
            "pond_alert_setting_audits",
            {
                "organization_id": tx.org,
                "unit_id": unit_id,
                "actor_id": tx.actor,
                "previous_value": Jsonb(serializable(before or {})),
                "new_value": Jsonb(serializable(row)),
            },
        )
        # 停用/改版不是水质恢复：旧事件保留为规则已变更，不伪造恢复时间。
        changed = changed_rule_ids(before["rules"] if before else [], row["rules"])
        if changed:
            tx.execute(
                """UPDATE farm.pond_alert_events SET status='RETIRED',updated_at=now(),revision=revision+1
 WHERE organization_id=%s AND unit_id=%s AND status='ACTIVE' AND rule_id=ANY(%s::uuid[])""",
                (tx.org, unit_id, changed),
            )
        return {
            "unit_id": unit_id,
            "version": row["version"],
            "rules": row["rules"],
            "base_rules": row["base_rules"],
            "protection_summary": protection,
            "notification_policy": row["notification_policy"],
            "metric_options": koi_manual.company_metric_options(tx, metric_options()),
            "channels": {"screen": "AVAILABLE", "miniapp": "CONFIGURATION_REQUIRED"},
        }

    # 权限和资源范围在回执重放之前重新核验。
    return tx.command(f"pond-alert-rules:{unit_id}", body, save)


def _protection_summary(tx, unit_id, setting):
    from . import species_alerts

    base = ((setting["base_rules"] if setting.get("base_rules") is not None else setting["rules"])
            if setting else [])
    return species_alerts.summary(tx, unit_id, base)


def center(
    tx,
    *,
    unit_id=None,
    station_id=None,
    status="ACTIVE",
    now=None,
    limit=200,
    exclude_unit_id=None,
    severity=None,
):
    tx.require("iot.alerts.read")
    if (
        status not in {"ACTIVE", "ALL"}
        or not isinstance(limit, int)
        or not 1 <= limit <= 200
        or severity not in {None, "WARNING", "CRITICAL"}
    ):
        fail("VALIDATION_FAILED", "预警筛选参数无效", 422)
    if unit_id:
        tx.resource("unit", unit_id)
    scope, params = tx.scope_sql("unit", "u")
    authorized = tx.all(
        f"""SELECT u.unit_id,u.station_id,u.status,u.unit_type,s.status AS station_status
 FROM farm.production_units u
 JOIN iot.stations s USING(organization_id,station_id)
 WHERE u.organization_id=%s AND ({scope}) AND (%s::uuid IS NULL OR u.unit_id=%s)
 AND (%s::uuid IS NULL OR u.station_id=%s)""",
        [tx.org, *params, unit_id, unit_id, station_id, station_id],
    )
    ids = [r["unit_id"] for r in authorized]
    health_ids = [
        r["unit_id"] for r in authorized if r["status"] == "ACTIVE" and r["station_status"] == "ACTIVE"
    ]
    if station_id and not authorized:
        fail()
    found = tx.all(
        """SELECT e.*,e.event_id AS alert_id FROM farm.pond_alert_events e WHERE organization_id=%s
 AND unit_id=ANY(%s::uuid[]) AND (%s='ALL' OR status='ACTIVE') AND NOT test_only
 AND (%s::uuid IS NULL OR unit_id<>%s) AND (%s::text IS NULL OR severity=%s)
 ORDER BY CASE severity WHEN 'CRITICAL' THEN 0 ELSE 1 END,triggered_at DESC,event_id DESC LIMIT %s""",
        (tx.org, ids, status, exclude_unit_id, exclude_unit_id, severity, severity, limit + 1),
    )
    for event in found:
        event["type_label"] = nutrient_risk.event_label(event, TYPE_LABELS[event["alert_type"]])
        event["risk_assessment"] = nutrient_risk.event_assessment(event)
        event["read_only"] = True
    evaluations = tx.all(
        "SELECT * FROM farm.pond_alert_evaluations WHERE organization_id=%s AND unit_id=ANY(%s::uuid[])",
        (tx.org, health_ids),
    )
    now = _now(now)
    configured = tx.all(
        """SELECT unit_id,updated_at,(SELECT count(*) FROM jsonb_array_elements(rules) rule
 WHERE rule->>'enabled'='true') AS rule_count FROM farm.pond_alert_settings WHERE organization_id=%s
 AND unit_id=ANY(%s::uuid[]) AND EXISTS(
 SELECT 1 FROM jsonb_array_elements(rules) rule WHERE rule->>'enabled'='true')""",
        (tx.org, health_ids),
    )
    settings_by_unit = {str(row["unit_id"]): row for row in configured}
    base = [row for row in evaluations if str(row["unit_id"]) in settings_by_unit]
    started_base = [
        row for row in base if row["evaluated_at"] >= settings_by_unit[str(row["unit_id"])]["updated_at"]
    ]
    sensor_evaluations = [row for row in started_base if row["rule_count"] > 0]
    complex_rules = (
        tx.all(
            """SELECT r.rule_id,r.active_version,r.effective_at,target.unit_id::uuid AS unit_id,
 s.evaluated_at,s.result FROM farm.company_alert_rules r
 CROSS JOIN LATERAL jsonb_array_elements_text(r.active_definition->'unit_ids') target(unit_id)
 LEFT JOIN farm.company_alert_rule_states s ON s.organization_id=r.organization_id AND s.rule_id=r.rule_id
 AND s.unit_id=target.unit_id::uuid AND s.rule_version=r.active_version AND NOT s.test_only
 WHERE r.organization_id=%s AND r.status='ENABLED' AND target.unit_id::uuid=ANY(%s::uuid[])""",
            (tx.org, health_ids),
        )
        if health_ids
        else []
    )
    started_complex = [
        row
        for row in complex_rules
        if row["evaluated_at"] is not None and row["evaluated_at"] >= row["effective_at"]
    ]
    required = len(configured) + len(complex_rules)
    checked = started_base + started_complex
    fresh = [row for row in checked if 0 <= (now - row["evaluated_at"]).total_seconds() <= 60]
    rule_count = sum(row["rule_count"] for row in configured) + len(complex_rules)
    started_rule_count = sum(
        settings_by_unit[str(row["unit_id"])]["rule_count"] for row in started_base
    ) + len(started_complex)
    from . import species_alerts

    standard_coverage = species_alerts.coverage(
        tx,
        [
            r["unit_id"]
            for r in authorized
            if r.get("unit_type") == "POND" and r["status"] == "ACTIVE" and r["station_status"] == "ACTIVE"
        ],
    )
    return {
        "items": found[:limit],
        "has_more": len(found) > limit,
        "next_cursor": None,
        "health": {
            "authorized_unit_count": len(ids),
            "evaluation_state": "NO_SCOPE"
            if not authorized
            else "NOT_STARTED"
            if not required or len(checked) < required
            else "RUNNING"
            if len(fresh) == required
            else "STALE",
            "last_evaluated_at": max((r["evaluated_at"] for r in checked), default=None),
            "monitored_units": sum(r["sensor_count"] > 0 for r in sensor_evaluations),
            "units_without_sensors": sum(r["sensor_count"] == 0 for r in sensor_evaluations),
            "unknown_sensor_units": len(health_ids) - len(sensor_evaluations),
            "unconfigured_units": len(health_ids) - len(configured),
            "stale_units": sum(r["stale_count"] > 0 for r in sensor_evaluations),
            "rule_count": rule_count,
            "started_rule_count": started_rule_count,
            "pending_rule_count": rule_count - started_rule_count,
            "unknown_rule_count": sum(row["result"].get("truth") == "UNKNOWN" for row in started_complex),
            **standard_coverage,
        },
        "as_of": now,
        "policy": {
            "page_read_triggers_evaluation": False,
            "notification_receipt_is_user_read": False,
            "diagnosis": False,
        },
    }


def _numeric(value):
    try:
        parsed = Decimal(str(value))
        return parsed if parsed.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _sensor_key(reading, test_only=False):
    # 无首条读数时source_type为空，首条DEVICE不能变成另一个探头。
    return ("test:" if test_only else "live:") + digest(
        {k: reading.get(k) for k in ("gateway_id", "channel_id", "point_id")}
    )


def _placement(reading):
    source = reading.get("collection_provenance") or {}
    return tuple(source.get(key) for key in (
        "deployment_period_id", "installation_period_id", "channel_instance_id",
    ))


def transition(rule, previous, reading, now, *, effective_since=None, current_latest=False):
    """纯状态机。重复和迟到读数不推进持续/恢复，坏质量也不解除原事件。"""
    now = _now(now)
    state = dict(previous or {})
    observed = instant(reading.get("observed_at"))
    last = instant(state.get("last_observed_at"))
    if observed is not None and last is not None and observed < last:
        # 乱序补传不能覆盖当前证据，也不能生成/解除在线风险。
        reading = state.get("reading", reading)
        observed = instant(reading.get("observed_at"))
    prior_reading = state.get("reading")
    if prior_reading and (prior_reading.get("current_source") is False
                          or _placement(prior_reading) != _placement(reading)):
        for clock in ("bad_since", "bad_type", "good_since"):
            state.pop(clock, None)
    state.setdefault("first_seen_at", now.isoformat())
    state["reading"] = serializable(reading)
    changes = []
    stale = observed is None or (now - observed).total_seconds() > rule.stale_after_seconds
    if stale:
        anchor = observed or last or instant(state["first_seen_at"])
        if (now - anchor).total_seconds() >= rule.stale_after_seconds:
            changes.append(("OPEN", "OFFLINE"))
        state["bad_since"] = None
        state["good_since"] = None
        return state, changes
    cutoff = (
        instant(effective_since) if effective_since is not None else instant(state.get("_rule_started_at"))
    )
    if cutoff is not None and observed < cutoff and not current_latest:
        # 增量历史不追溯；当前latest允许立即按新规判断，计时仅从生效之后开始。
        state["bad_since"] = None
        state["bad_type"] = None
        state["good_since"] = None
        return state, changes
    value = _numeric(reading.get("value_text"))
    future = observed > now + timedelta(seconds=5)
    newer = last is None or observed > last
    if newer and not future:
        state["last_observed_at"] = observed.isoformat()
    trustworthy = (
        reading.get("quality") == "GOOD"
        and reading.get("calibration_state") in {"VERIFIED", "AUTO_CHECKED"}
        and value is not None
        and not future
        and metric_reference_valid(reading, rule.metric_code)
    )
    provenance = reading.get("collection_provenance") or {}
    if provenance and provenance.get("resolution_state") != "RESOLVED":
        trustworthy = False
    if not trustworthy:
        changes.append(("OPEN", "DATA_QUALITY"))
        state["bad_since"] = None
        state["good_since"] = None
        return state, changes
    # stale/quality事件也必须由严格更新的可信读数恢复，重复旧值不会恢复。
    if not newer:
        return state, changes
    if last is not None and (observed - last).total_seconds() > rule.stale_after_seconds:
        state["bad_since"] = None
        state["good_since"] = None
    state["last_observed_at"] = observed.isoformat()
    candidate_at = max(observed, cutoff) if cutoff is not None else observed
    changes.extend([("RECOVER", "OFFLINE"), ("RECOVER", "DATA_QUALITY")])
    low = Decimal(rule.lower) if rule.lower is not None else None
    high = Decimal(rule.upper) if rule.upper is not None else None
    breach = (
        "LOW" if low is not None and value < low else "HIGH" if high is not None and value > high else None
    )
    if breach:
        if state.get("bad_type") != breach or not state.get("bad_since"):
            state["bad_since"] = candidate_at.isoformat()
        state["bad_type"] = breach
        state["good_since"] = None
        if (candidate_at - instant(state["bad_since"])).total_seconds() >= rule.sustain_seconds:
            changes.append(("OPEN", breach))
    else:
        state["bad_since"] = None
        state["bad_type"] = None
        recovery_low = Decimal(rule.recovery_lower or rule.lower) if low is not None else None
        recovery_high = Decimal(rule.recovery_upper or rule.upper) if high is not None else None
        in_recovery = (recovery_low is None or value >= recovery_low) and (
            recovery_high is None or value <= recovery_high
        )
        if in_recovery:
            state.setdefault("good_since", None)
            state["good_since"] = state["good_since"] or candidate_at.isoformat()
            if (candidate_at - instant(state["good_since"])).total_seconds() >= rule.recovery_seconds:
                changes.extend([("RECOVER", "LOW"), ("RECOVER", "HIGH")])
        else:
            state["good_since"] = None
    return state, changes


def _outbox(tx, event, policy, now):
    if (
        event["test_only"]
        or policy.get("mode", "DISABLED") == "DISABLED"
        or event.get("evidence", {}).get("current_source") is False
    ):
        return
    repeat = policy.get("repeat_seconds")
    slot = max(0, int((now - event["triggered_at"]).total_seconds()) // repeat) if repeat else 0
    payload = {
        **serializable(event),
        "alert_id": str(event["event_id"]),
        "type_label": nutrient_risk.event_label(event, TYPE_LABELS[event["alert_type"]]),
        "notification_policy": policy,
    }
    tx.execute(
        """INSERT INTO farm.pond_alert_outbox(organization_id,event_id,unit_id,channel,
 next_attempt_at,payload,test_only,repeat_slot,notification_generation,created_at)
 VALUES(%s,%s,%s,'MINIAPP',%s,%s,false,%s,%s,%s)
 ON CONFLICT(event_id,notification_generation,repeat_slot) DO NOTHING""",
        (
            tx.org,
            event["event_id"],
            event["unit_id"],
            now,
            Jsonb(payload),
            slot,
            event["notification_generation"],
            now,
        ),
    )


def _apply(tx, unit, setting, rule, sensor_key, reading, changes, now, test_only,
           *, notify=True, defer=False, historical_end=None):
    # 规则语义独立冻结；仅通知策略改版不改变风险依据，也不阻止同次风险的持续提醒。
    for action, kind in changes:
        evidence = {**serializable(reading), "_alert_rule": rule.model_dump(mode="json")}
        should_notify = notify
        key = digest([str(unit["unit_id"]), str(rule.rule_id), sensor_key, kind, test_only])
        old = None
        if historical_end is None:
            old = tx.one(
                """SELECT * FROM farm.pond_alert_events WHERE organization_id=%s
 AND fingerprint=%s AND status='ACTIVE' FOR UPDATE""",
                (tx.org, key),
            )
        else:
            started = instant(reading["observed_at"])
            overlap = tx.one(
                """SELECT event_id FROM farm.pond_alert_events
 WHERE organization_id=%s AND unit_id=%s AND rule_id=%s AND NOT test_only
 AND (fingerprint=%s OR evidence->>'_stream_fingerprint'=%s)
 AND coalesce((evidence->>'_episode_observed_at')::timestamptz,observed_at,triggered_at)<%s
 AND (status='ACTIVE' OR coalesce(
   (evidence->>'recovery_observed_at')::timestamptz,
   (evidence->>'observed_at')::timestamptz,recovered_at)>%s)
 LIMIT 1""",
                (tx.org, unit["unit_id"], rule.rule_id, key, key, historical_end, started),
            )
            if overlap:
                continue
            evidence.update(history_only=not notify, completed_on_discovery=True,
                            _stream_fingerprint=key, _episode_observed_at=started.isoformat(),
                            recovery_observed_at=historical_end.isoformat())
            key = digest([key, reading["event_id"]])
        if action == "RECOVER":
            if old:
                old_evidence = old.get("evidence") or {}
                deferred = old_evidence.get("_deferred_alert")
                evidence["_episode_observed_at"] = old_evidence.get("_episode_observed_at")
                evidence["recovery_observed_at"] = evidence.get("observed_at")
                evidence["_species_protection_at_trigger"] = old.get("evidence", {}).get(
                    "_species_protection_at_trigger", old.get("evidence", {}).get("species_protection"))
                tx.execute(
                    """UPDATE farm.pond_alert_events SET status='RECOVERED',recovered_at=%s,updated_at=%s,
 revision=revision+1,evidence=%s WHERE organization_id=%s AND event_id=%s""",
                    (now, now, Jsonb(evidence), tx.org, old["event_id"]),
                )
                if deferred and (received := instant(deferred.get("received_at"))) is not None:
                    recovered = instant(reading.get("observed_at"))
                    if recovered is not None and received < recovered:
                        _outbox(tx, old, setting["notification_policy"], now)
            continue
        definition = get_metric(rule.metric_code)
        threshold = (
            "；".join(
                [
                    *([f"低于{rule.lower}{definition.unit}"] if rule.lower is not None else []),
                    *([f"高于{rule.upper}{definition.unit}"] if rule.upper is not None else []),
                ]
            )
            if kind in {"LOW", "HIGH"}
            else f"超过{rule.stale_after_seconds}秒未收到数据"
            if kind == "OFFLINE"
            else "质量、校准或归属待核验"
        )
        pond = str(unit["code"]) + "号塘" if unit.get("code") else unit["name"]
        title = f"{unit['base_name']} · {pond} · {definition.name}{TYPE_LABELS[kind]}"
        if old:
            old_evidence = old.get("evidence") or {}
            deferred = old_evidence.get("_deferred_alert")
            evidence["_episode_observed_at"] = old_evidence.get("_episode_observed_at")
            if deferred:
                evidence["_deferred_alert"] = deferred
                should_notify = False
            evidence["_species_protection_at_trigger"] = old.get("evidence", {}).get(
                "_species_protection_at_trigger", old.get("evidence", {}).get("species_protection"))
            old = tx.one(
                """UPDATE farm.pond_alert_events SET value=%s,observed_at=%s,evidence=%s,updated_at=%s,
 revision=revision+1 WHERE organization_id=%s AND event_id=%s RETURNING *""",
                (
                    reading.get("value_text"),
                    instant(reading.get("observed_at")),
                    Jsonb(evidence),
                    now,
                    tx.org,
                    old["event_id"],
                ),
            )
        else:
            evidence.setdefault("_episode_observed_at", evidence.get("observed_at"))
            if defer:
                evidence["_deferred_alert"] = {"received_at": evidence.get("received_at")}
            evidence["_species_protection_at_trigger"] = reading.get("species_protection")
            old = tx.insert(
                "pond_alert_events",
                {
                    "event_id": uuid4(),
                    "organization_id": tx.org,
                    "unit_id": unit["unit_id"],
                    "station_id": unit["station_id"],
                    "rule_id": rule.rule_id,
                    "rule_version": setting["version"],
                    "fingerprint": key,
                    "alert_type": kind,
                    "severity": rule.severity if kind in {"LOW", "HIGH"} else "WARNING",
                    "status": "RECOVERED" if historical_end is not None else "ACTIVE",
                    "metric_code": rule.metric_code,
                    "metric_label": definition.name,
                    "value": reading.get("value_text"),
                    "unit": definition.unit,
                    "threshold_text": threshold,
                    "base_name": unit["base_name"],
                    "pond_code": unit.get("code") or "",
                    "pond_name": unit["name"],
                    "title": title,
                    "message": title + "，" + threshold,
                    "source_type": reading.get("source_type") or "DEVICE",
                    "test_only": test_only,
                    "evidence": Jsonb(evidence),
                    "triggered_at": instant(reading["observed_at"]) if historical_end is not None else now,
                    "recovered_at": historical_end,
                    "observed_at": instant(reading.get("observed_at")),
                    "updated_at": now,
                },
            )
        if should_notify:
            _outbox(tx, old, setting["notification_policy"], now)


def _apply_observation_batch(tx, unit, rule, actions, now, *, has_more):
    """同批内闭合的异常，按首次收到异常的时间决定是否发提醒。"""
    opens = {}
    suppressed = set()
    for index, (key, reading, action, kind) in enumerate(actions):
        if kind not in {"LOW", "HIGH"}:
            continue
        episode = (key, kind)
        if action == "OPEN":
            opens.setdefault(episode, []).append(index)
        elif candidates := opens.pop(episode, []):
            received = instant(actions[candidates[0]][1].get("received_at"))
            recovered = instant(reading["observed_at"])
            if received is None or received >= recovered:
                suppressed.update(candidates)
    pending = {index for indexes in opens.values() for index in indexes} if has_more else set()
    for index, (key, reading, action, kind) in enumerate(actions):
        defer = index in pending
        _apply(tx, unit, unit, rule, key, reading, [(action, kind)], now, False,
               notify=index not in suppressed and not defer, defer=defer)


def _apply_late_observations(tx, unit, rule, key, current, now, effective_since):
    """复用按测点分页的事实查询，避免回放起点受消费批次切割。"""
    from .alert_rule_center import live_observations

    end = instant(current["observed_at"])
    start = max(effective_since, now - timedelta(seconds=rule.stale_after_seconds))
    if end is None or end <= start:
        return True
    selector = [(rule.metric_code, str(current.get("point_id") or ""), current.get("channel_id") or "")]
    rows, truncated = live_observations(tx, unit["unit_id"], start, end, [rule.metric_code], selector)
    if truncated:
        return False
    earlier = sorted(
        (row for row in rows if _sensor_key(row) == key and row.get("source_type") == "DEVICE"
         and row.get("current_source") is True and instant(row["observed_at"]) < end),
        key=lambda row: instant(row["observed_at"]),
    )
    state, opens = {}, {}
    for reading in [*earlier, current]:
        observed = instant(reading["observed_at"])
        if _placement(reading) != _placement(current):
            state, opens = {}, {}
            continue
        state, changes = transition(rule, state, reading, observed, effective_since=effective_since)
        for action, kind in changes:
            if kind not in {"LOW", "HIGH"}:
                continue
            if action == "OPEN":
                opens.setdefault(kind, reading)
            elif trigger := opens.pop(kind, None):
                received = instant(trigger.get("received_at"))
                _apply(tx, unit, unit, rule, key, trigger, [("OPEN", kind)], now, False,
                       notify=received is not None and received < observed, historical_end=observed)
    return True


def evaluate(tx, *, now=None, test_only=False):
    """单次正常身份事务；原始读数始终从既有租户/塘归属RPC读取。"""
    tx.require("iot.alerts.read")
    tx.require("iot.telemetry.read")
    now = _now(now)
    scope, params = tx.scope_sql("unit", "u")
    selected = tx.all(
        f"""SELECT u.*,s.name AS base_name,c.version,c.rules,c.notification_policy,
 c.base_rules,c.updated_at AS configured_at,c.created_at AS first_configured_at
 FROM farm.production_units u JOIN iot.stations s USING(station_id)
 JOIN farm.pond_alert_settings c ON c.organization_id=u.organization_id AND c.unit_id=u.unit_id
 WHERE u.organization_id=%s AND u.status='ACTIVE' AND s.status='ACTIVE' AND ({scope}) ORDER BY u.unit_id""",
        [tx.org, *params],
    )
    processed = 0
    has_more = False
    for unit in selected:
        tx.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            (f"pond-alert-evaluate:{tx.org}:{unit['unit_id']}",),
        )
        unavailable_rules = [
            r for r in unit['rules'] if r.get('enabled') and get_metric(r.get('metric_code')) is None
        ]
        selected_rules = [AlertRule.model_validate(r) for r in unit['rules']
                          if r.get('enabled') and get_metric(r.get('metric_code')) is not None]
        from . import species_alerts

        base_rules = unit["base_rules"] if unit.get("base_rules") is not None else unit["rules"]
        protection = species_alerts.evidence(tx, unit["unit_id"], base_rules)
        codes = sorted({r.metric_code for r in selected_rules})
        if not codes:
            if test_only:
                continue
            tx.execute(
                """INSERT INTO farm.pond_alert_evaluations
 (organization_id,unit_id,actor_id,evaluated_at,sensor_count,stale_count,rule_count,evaluation_state)
 VALUES(%s,%s,%s,%s,0,0,0,%s) ON CONFLICT(organization_id,unit_id)
 DO UPDATE SET actor_id=excluded.actor_id,evaluated_at=excluded.evaluated_at,
 sensor_count=0,stale_count=0,rule_count=0,evaluation_state=excluded.evaluation_state""",
                (tx.org, unit["unit_id"], tx.actor, now, "UNKNOWN" if unavailable_rules else "DISABLED"),
            )
            continue
        stream = (
            tx.one(
                "SELECT farm.pond_alert_observations(%s,%s,%s) AS observations",
                (unit["unit_id"], unit["first_configured_at"], 200),
            )["observations"]
            if not test_only
            else {"items": [], "has_more": False}
        )
        has_more = has_more or stream["has_more"]
        facts = tx.one("SELECT farm.overview_iot(%s,%s,%s) AS facts", ([unit["unit_id"]], [], codes))["facts"]
        readings = [r for r in facts["readings"] if str(r.get("unit_id")) == str(unit["unit_id"])]
        # TEST_ONLY 与正式读取、状态和通知隔离；未知source不能伪装成DEVICE。
        eligible = (
            [
                r
                for r in readings
                if r.get("source_type") == "DEVICE"
                or r.get("source_type") is None
                and r.get("observed_at") is None
            ]
            if not test_only
            else [r for r in readings if r.get("source_type") in {"TEST_ONLY", "TEST_GENERATOR"}]
        )
        eligible = [{**r, "current_source": True, "species_protection": protection} for r in eligible]
        stale_keys, history_review = set(), set()
        for rule in selected_rules:
            states = tx.all(
                "SELECT * FROM farm.pond_alert_states WHERE organization_id=%s AND unit_id=%s AND rule_id=%s",
                (tx.org, unit["unit_id"], rule.rule_id),
            )
            prefix = "test:" if test_only else "live:"
            previous = {
                r["sensor_key"]: r["state"]
                for r in states
                if r["state"].get("_alert_rule") == rule.model_dump(mode="json")
                and r["sensor_key"].startswith(prefix)
            }
            same_settings = bool(previous) and all(
                state["rule_version"] == unit["version"]
                for state in states
                if state["sensor_key"] in previous
            )
            effective_since = rule_effective_since(tx, unit, rule, previous, same_settings=same_settings)
            previous = {
                key: state
                for key, state in previous.items()
                if instant(state.get("_rule_started_at")) == effective_since
            }
            # 每条新入库的已证明归属事实均消费；先低后恢复即使发生在同一扫描间隔内也保留事件。
            # 迟到、旧配置/旧塘来源和规则启用前历史不能新通知或解除当前风险。
            actions, late = [], {}
            ordered = sorted(stream["items"], key=lambda row: instant(row.get("observed_at")) or now)
            for reading in ordered:
                reading = {**reading, "species_protection": protection}
                observed = instant(reading.get("observed_at"))
                if (
                    reading.get("metric_code") != rule.metric_code
                    or reading.get("source_type") != "DEVICE"
                    or reading.get("current_source") is not True
                    or observed is None
                    or observed < effective_since
                    or observed > now + timedelta(seconds=5)
                    or (now - observed).total_seconds() > rule.stale_after_seconds
                ):
                    continue
                key = _sensor_key(reading)
                prior = previous.get(key, {})
                last = instant(prior.get("last_observed_at"))
                if last is not None and observed <= last:
                    if observed < last and prior.get("reading", {}).get("current_source") is True:
                        late.setdefault(key, (prior["reading"], []))[1].append(reading["event_id"])
                    continue
                state, changes = transition(rule, prior, reading, now, effective_since=effective_since)
                state["_rule_started_at"] = effective_since.isoformat()
                actions.extend((key, reading, action, kind) for action, kind in changes)
                previous[key] = state
            _apply_observation_batch(tx, unit, rule, actions, now, has_more=stream["has_more"])
            for key, (current, events) in late.items():
                if not _apply_late_observations(tx, unit, rule, key, current, now, effective_since):
                    history_review.update(events)
            # 有下一批时不能提前用latest推进水位，否则未消费的间隔内低值会被误当迟到。
            by_key = {
                _sensor_key(r, test_only): r
                for r in eligible
                if r.get("metric_code") == rule.metric_code and not stream["has_more"]
            }
            # 测点消失/解绑不得自动解除未恢复预警；保留最后证据并启动断流判断。
            for key, state in previous.items():
                if key in by_key:
                    continue
                if not stream["has_more"] and key not in {_sensor_key(r, test_only) for r in eligible}:
                    # 已从当前来源目录移出，不能在原塘凭旧缓存新报设备离线。
                    # 未恢复的风险保留；位置变化不等于水质已经恢复。
                    state["reading"] = {
                        **state["reading"],
                        "current_source": False,
                        "source_state": "MOVED_OR_UNASSIGNED",
                    }
                    tx.execute(
                        """UPDATE farm.pond_alert_events SET evidence=evidence||%s,
 updated_at=%s,revision=revision+1 WHERE organization_id=%s AND unit_id=%s AND rule_id=%s
 AND status='ACTIVE' AND fingerprint=ANY(%s::text[])""",
                        (
                            Jsonb({"current_source": False, "source_state": "MOVED_OR_UNASSIGNED"}),
                            now,
                            tx.org,
                            unit["unit_id"],
                            rule.rule_id,
                            [
                                digest([str(unit["unit_id"]), str(rule.rule_id), key, kind, test_only])
                                for kind in TYPE_LABELS
                            ],
                        ),
                    )
                    # 仍保存来源状态，但不调用状态机制造离线/恢复事实。
                    tx.execute(
                        """UPDATE farm.pond_alert_states SET state=%s,updated_at=%s,rule_version=%s
 WHERE organization_id=%s AND unit_id=%s AND rule_id=%s AND sensor_key=%s""",
                        (
                            Jsonb(serializable(state)),
                            now,
                            unit["version"],
                            tx.org,
                            unit["unit_id"],
                            rule.rule_id,
                            key,
                        ),
                    )
                    continue
                by_key.setdefault(key, state["reading"])
            for key, reading in by_key.items():
                state, changes = transition(
                    rule,
                    previous.get(key),
                    reading,
                    now,
                    effective_since=effective_since,
                    current_latest=True,
                )
                state["_alert_rule"] = rule.model_dump(mode="json")
                state["_rule_started_at"] = effective_since.isoformat()
                if any(k == "OFFLINE" and a == "OPEN" for a, k in changes):
                    stale_keys.add(key)
                _apply(tx, unit, unit, rule, key, reading, changes, now, test_only)
                tx.execute(
                    """INSERT INTO farm.pond_alert_states
 (organization_id,unit_id,rule_id,sensor_key,rule_version,state,updated_at)
 VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(organization_id,unit_id,rule_id,sensor_key)
 DO UPDATE SET rule_version=excluded.rule_version,state=excluded.state,updated_at=excluded.updated_at""",
                    (
                        tx.org,
                        unit["unit_id"],
                        rule.rule_id,
                        key,
                        unit["version"],
                        Jsonb(serializable(state)),
                        now,
                    ),
                )
                processed += 1
        if test_only:
            continue
        for reading in stream["items"]:
            tx.execute(
                """INSERT INTO farm.pond_alert_consumed_observations
 (organization_id,unit_id,event_id,observed_at,stored_at,outcome,consumed_at)
 VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (
                    tx.org,
                    unit["unit_id"],
                    reading["event_id"],
                    reading["observed_at"],
                    reading["stored_at"],
                    "HISTORY_REVIEW_REQUIRED" if reading["event_id"] in history_review
                    else "CONSUMED" if reading.get("current_source") else "HISTORICAL_SOURCE",
                    now,
                ),
            )
        for event in tx.all(
            """SELECT * FROM farm.pond_alert_events WHERE organization_id=%s AND unit_id=%s
 AND status='ACTIVE' AND NOT test_only""",
            (tx.org, unit["unit_id"]),
        ):
            if event.get("evidence", {}).get("_deferred_alert"):
                if stream["has_more"]:
                    continue
                tx.execute(
                    """UPDATE farm.pond_alert_events SET evidence=evidence-'_deferred_alert'
                    WHERE organization_id=%s AND event_id=%s""",
                    (tx.org, event["event_id"]),
                )
            _outbox(tx, event, unit["notification_policy"], now)
        tx.execute(
            """INSERT INTO farm.pond_alert_evaluations
 (organization_id,unit_id,actor_id,evaluated_at,sensor_count,stale_count,rule_count,evaluation_state)
 VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(organization_id,unit_id)
 DO UPDATE SET actor_id=excluded.actor_id,
 evaluated_at=excluded.evaluated_at,sensor_count=excluded.sensor_count,stale_count=excluded.stale_count,
 rule_count=excluded.rule_count,evaluation_state=excluded.evaluation_state""",
            (
                tx.org,
                unit["unit_id"],
                tx.actor,
                now,
                len({_sensor_key(r) for r in eligible}),
                len(stale_keys),
                len(selected_rules),
                "UNKNOWN" if unavailable_rules or history_review
                else "NO_SENSORS" if not eligible else "EVALUATED",
            ),
        )
    return {
        "evaluated_units": len(selected),
        "evaluated_sensors": processed,
        "evaluated_at": now,
        "test_only": test_only,
        "has_more": has_more,
    }
