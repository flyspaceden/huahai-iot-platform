"""有界公司规则评价；由既有worker显式调用，不启动通知或设备控制。"""

from datetime import timedelta
from uuid import uuid4

from psycopg.types.json import Jsonb

from . import alert_rule_center as center
from . import alert_weather, pond_alerts
from .repository import digest, serializable


def _unknown(reason):
    return {
        "truth": "UNKNOWN",
        "missing": [reason],
        "evidence": [],
        "observed_at": None,
        "input_fingerprint": None,
    }


def _applicability(tx, unit_id, definition):
    if not definition.get("species_ids") and not definition.get("standard_ids"):
        return True, None
    row = tx.one(
        "SELECT entries,updated_at FROM farm.pond_species_alerts WHERE organization_id=%s AND unit_id=%s",
        (tx.org, unit_id),
    )
    if not row:
        return False, None
    return bool(center.matching_entries(row["entries"], definition)), row["updated_at"]


def _matched_sources(tx, unit_id, definition):
    from . import species_alerts

    row = species_alerts._row(tx, unit_id)
    _, standards = species_alerts._catalog(tx)
    entries = species_alerts._enrich(row["entries"] if row else [], standards)
    return [
        {
            key: entry.get(key)
            for key in (
                "entry_id",
                "species_id",
                "species_name",
                "stage_name",
                "standard_id",
                "standard_version",
                "source_label",
                "arrival_at",
                "source_issue",
            )
        }
        | {"protection_version": row["version"]}
        for entry in center.matching_entries(entries, definition)
    ]


def _requires_forecast(result):
    if type(result.get("requires_forecast")) is bool:
        return result["requires_forecast"]
    return any(
        row.get("condition", {}).get("source") == "WEATHER_FORECAST"
        for row in center.supporting_results(result)
    )


def _event(tx, rule, unit, result, action, now, definition, policy, *, drill=None):
    rule_id, unit_id = rule["rule_id"], unit["unit_id"]
    fingerprint = digest(
        ["company-rule", str(rule_id), str(unit_id), rule["active_version"], False]
        if drill is None
        else [
            "company-rule-drill",
            str(drill.manifest.run_id),
            str(rule_id),
            str(unit_id),
            rule["active_version"],
            True,
        ]
    )
    old = tx.one(
        "SELECT * FROM farm.pond_alert_events WHERE organization_id=%s AND fingerprint=%s "
        "AND status='ACTIVE' FOR UPDATE",
        (tx.org, fingerprint),
    )
    if action == "RECOVER":
        if old:
            # 触发证据保持冻结，恢复另存，不覆盖为当前配置。
            tx.execute(
                "UPDATE farm.pond_alert_events SET status='RECOVERED',recovered_at=%s,updated_at=%s,"
                "revision=revision+1,evidence=evidence||%s WHERE organization_id=%s AND event_id=%s",
                (now, now, Jsonb({"recovery_result": serializable(result)}), tx.org, old["event_id"]),
            )
        return
    kind = "FORECAST" if _requires_forecast(result) else "RULE"
    observed_at = pond_alerts.instant(
        (result.get("forecast_issued_at") or result.get("observed_at"))
        if kind == "FORECAST"
        else (result.get("clock_at") if result.get("clock_mode") == "OBSERVATION" else None)
        or result.get("observed_at")
    )
    previous_event_id = None
    if old and old["alert_type"] != kind:
        previous_event_id = old["event_id"]
        # 来源类别变更另记当前事实；退役不冒充恢复，旧触发证据及个人mute保持原事件。
        tx.execute(
            "UPDATE farm.pond_alert_events SET status='RETIRED',updated_at=%s,revision=revision+1,"
            "evidence=evidence||%s WHERE organization_id=%s AND event_id=%s",
            (
                now,
                Jsonb({"retired_reason": "SUPPORT_SOURCE_CHANGED", "next_support_type": kind}),
                tx.org,
                previous_event_id,
            ),
        )
        old = None
    if old:
        old = tx.one(
            "UPDATE farm.pond_alert_events SET evidence=evidence||%s,"
            "observed_at=%s,updated_at=%s,revision=revision+1 "
            "WHERE organization_id=%s AND event_id=%s RETURNING *",
            (
                Jsonb(
                    serializable(
                        {
                            "latest_condition_result": result,
                            "latest_source_versions": result.get("source_versions", []),
                        }
                    )
                ),
                observed_at,
                now,
                tx.org,
                old["event_id"],
            ),
        )
        if drill is None:
            pond_alerts._outbox(tx, old, policy, now)
        return
    supporting = [
        item.get("condition") for item in center.supporting_results(result) if item.get("condition")
    ]
    first = next(
        leaf
        for leaf in supporting + center.leaves(definition["condition"])
        if pond_alerts.get_metric(leaf.get("metric_code")) is not None
    )
    bound = pond_alerts.get_metric(first["metric_code"])
    metric = {"label": bound.name, "unit": bound.unit}
    title = f"{unit['base_name']} · {unit.get('code') or unit['name']}号塘 · {definition['title']}"
    evidence = {
        "condition_result": serializable(result),
        "previous_event_id": str(previous_event_id) if previous_event_id else None,
        "_company_rule": {**definition, "unit_ids": [str(unit_id)]},
        "_company_rule_hash": digest(definition),
        "company_rule_version": rule["active_version"],
        "rule_metric_bindings": rule.get("active_metric_bindings"),
        "evaluated_metric_bindings": result.get("metric_bindings"),
        "source_versions": result.get("source_versions", []),
        "matched_sources": _matched_sources(tx, unit_id, definition),
        "current_source": True,
        "baseline_versions": [
            {"baseline_id": leaf["baseline_id"], "version": leaf["baseline_version"]}
            for leaf in center.leaves(definition["condition"])
            if leaf["statistic"] == "DEVIATION_PERCENT"
        ],
    }
    if drill is not None:
        evidence["drill"] = drill.metadata()
    event = tx.insert(
        "pond_alert_events",
        {
            "event_id": uuid4(),
            "organization_id": tx.org,
            "unit_id": unit_id,
            "station_id": unit["station_id"],
            "rule_id": rule_id,
            "rule_version": rule["active_version"],
            "fingerprint": fingerprint,
            "alert_type": kind,
            "severity": definition["severity"],
            "status": "ACTIVE",
            "metric_code": first["metric_code"],
            "metric_label": metric["label"],
            "value": None,
            "unit": metric["unit"],
            "threshold_text": definition["title"],
            "base_name": unit["base_name"],
            "pond_code": unit.get("code") or "",
            "pond_name": unit["name"],
            "title": title,
            "message": title,
            "source_type": (
                "TEST_GENERATOR"
                if drill is not None
                else "WEATHER_FORECAST"
                if kind == "FORECAST"
                else "DEVICE"
            ),
            "test_only": drill is not None,
            "evidence": Jsonb(evidence),
            "triggered_at": now,
            "observed_at": observed_at,
            "updated_at": now,
        },
    )
    if drill is None:
        pond_alerts._outbox(tx, event, policy, now)


def evaluate(tx, *, now=None, test_only=False):
    tx.require("iot.alerts.read")
    tx.require("iot.telemetry.read")
    now = pond_alerts._now(now)
    # 正式规则不会把测试事实写入正式状态/事件/发件箱。
    if test_only:
        return {"evaluated_rules": 0, "evaluated_units": 0, "test_only": True, "has_more": False}
    return _evaluate(tx, now=now)


def evaluate_drill(tx, manifest, step):
    """仅由本地runner传入服务端清单；不接受HTTP采样，不启动发件或控制。"""
    from .alert_drills import execute

    return execute(
        tx, manifest, step, lambda context: _evaluate(tx, now=context.step.evaluated_at, drill=context)
    )


def _evaluate(tx, *, now, drill=None):
    from .rule_engine import in_time_window, transition

    center._lock(tx)
    rules = (
        drill.rules
        if drill is not None
        else tx.all(
            "SELECT * FROM farm.company_alert_rules WHERE organization_id=%s AND status='ENABLED' "
            "ORDER BY rule_id",
            (tx.org,),
        )
    )
    units = {
        str(row["unit_id"]): row
        for row in ([drill.unit] if drill is not None else center._units(tx))
        if row["status"] == "ACTIVE" and row.get("station_status", "ACTIVE") == "ACTIVE"
    }
    selected = {}
    for rule in rules:
        for value in rule["active_definition"]["unit_ids"]:
            if str(value) in units:
                selected.setdefault(str(value), []).append(rule)
    count = 0
    for unit_id, group in selected.items():
        unit = units[unit_id]
        tx.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            (f"pond-alert-evaluate:{tx.org}:{unit_id}",),
        )
        # 同塘所有规则共用一次有界事实查询，基础低氧由前一既有evaluate先处理。
        duration = max(
            max(
                (
                    leaf.get("window_seconds", 0)
                    for leaf in center.leaves(row["active_definition"]["condition"])
                ),
                default=0,
            )
            + row["active_definition"]["stale_after_seconds"]
            for row in group
        )
        if any(
            leaf["statistic"] == "DAY_RANGE"
            for rule in group
            for leaf in center.leaves(rule["active_definition"]["condition"])
        ):
            duration = max(duration, 172800)
        duration = min(604800, max(duration, 1))
        if drill is None:
            rows, truncated = center.observations(tx, unit["unit_id"], now - timedelta(seconds=duration), now)
        else:
            rows, truncated = drill.inputs(now - timedelta(seconds=duration), now), False
        weather_source = (
            alert_weather._source(tx, unit["station_id"], lock=True)
            if drill is None
            and any(
                leaf["source"] != "WATER"
                for rule in group
                for leaf in center.leaves(rule["active_definition"]["condition"])
            )
            else None
        )
        weather_allowed = drill is None and (
            tx.is_company_permission_owner() or "iot.weather.read" in tx.permissions()
        )
        if weather_allowed and any(
            leaf["source"] == "WEATHER_FORECAST"
            for rule in group
            for leaf in center.leaves(rule["active_definition"]["condition"])
        ):
            rows.extend(alert_weather.inputs(tx, unit["station_id"], unit["unit_id"], now))
        weather_truncated = False
        if weather_allowed and any(
            leaf["source"] == "WEATHER_OBSERVED"
            for rule in group
            for leaf in center.leaves(rule["active_definition"]["condition"])
        ):
            from .alert_weather_observed import observed_inputs

            observed = observed_inputs(
                tx, unit["station_id"], unit["unit_id"], now - timedelta(seconds=duration), now
            )
            rows.extend(observed["items"])
            weather_truncated = observed["has_more"]
        settings = (
            None
            if drill is not None
            else tx.one(
                "SELECT notification_policy FROM farm.pond_alert_settings WHERE organization_id=%s "
                "AND unit_id=%s",
                (tx.org, unit["unit_id"]),
            )
        )
        policy = settings["notification_policy"] if settings else {"mode": "ALL_AUTHORIZED"}
        for rule in group:
            definition = rule["active_definition"]
            previous = tx.one(
                "SELECT * FROM farm.company_alert_rule_states WHERE organization_id=%s AND rule_id=%s "
                + (
                    "AND unit_id=%s AND test_only FOR UPDATE"
                    if drill is not None
                    else "AND unit_id=%s AND NOT test_only FOR UPDATE"
                ),
                (tx.org, rule["rule_id"], unit["unit_id"]),
            )
            applicable, applicability_at = _applicability(tx, unit["unit_id"], definition)
            effective = (
                max(rule["effective_at"], applicability_at) if applicability_at else rule["effective_at"]
            )
            if weather_source and any(
                leaf["source"] != "WATER" for leaf in center.leaves(definition["condition"])
            ):
                effective = max(effective, weather_source["updated_at"])
            if not applicable:
                result = _unknown("当前保护来源不匹配规则适用范围")
            elif not in_time_window(definition.get("time_window"), now):
                result = _unknown("当前不在规则适用时段")
            else:
                result = center._result(
                    definition,
                    rows,
                    now=now,
                    unit_id=unit["unit_id"],
                    truncated=truncated,
                    baselines=center.rule_baselines(tx, definition),
                    unavailable_sources=(
                        ({"WEATHER_OBSERVED"} if weather_truncated else set())
                        | ({"WEATHER_OBSERVED", "WEATHER_FORECAST"} if not weather_allowed else set())
                    )
                    if drill is None
                    else set(),
                    test_only=drill is not None,
                )
            state = (
                previous["state"] if previous and previous["rule_version"] == rule["active_version"] else {}
            )
            state, changes = transition(
                state,
                result,
                now=now,
                effective_at=effective,
                sustain_seconds=definition["sustain_seconds"],
                recovery_seconds=definition["recovery_seconds"],
                stale_after_seconds=definition["stale_after_seconds"],
            )
            if drill is not None:
                state["drill"] = drill.metadata()
                result["drill"] = drill.metadata()
            tx.execute(
                "INSERT INTO farm.company_alert_rule_states(organization_id,rule_id,unit_id,rule_version,"
                "test_only,state,result,evaluated_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT(organization_id,rule_id,unit_id,test_only) DO UPDATE SET "
                "rule_version=excluded.rule_version,"
                "state=excluded.state,result=excluded.result,evaluated_at=excluded.evaluated_at",
                (
                    tx.org,
                    rule["rule_id"],
                    unit["unit_id"],
                    rule["active_version"],
                    drill is not None,
                    Jsonb(serializable(state)),
                    Jsonb(serializable(result)),
                    now,
                ),
            )
            for action in changes:
                _event(tx, rule, unit, result, action, now, definition, policy, drill=drill)
            if state.get("active") and result["truth"] == "TRUE" and not changes:
                _event(tx, rule, unit, result, "OPEN", now, definition, policy, drill=drill)
            count += 1
    return {
        "evaluated_rules": count,
        "evaluated_units": len(selected),
        "test_only": drill is not None,
        "has_more": False,
    }
